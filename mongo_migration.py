"""Non-destructive SQL/legacy-state snapshot export to MongoDB collections.

This is a migration staging tool, not a runtime SQLAlchemy replacement or a
cutover switch. It writes to a new run-specific namespace and never deletes or
rewrites source rows or existing Mongo collections.
"""
from __future__ import annotations

import base64
from datetime import date, datetime, time
from decimal import Decimal
import hashlib
import json
import re
import uuid

from sqlalchemy import CheckConstraint, MetaData, UniqueConstraint, func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session


BATCH_SIZE = 500


def _json_safe(value):
    """Preserve otherwise lossy SQL values in explicit, reversible wrappers."""
    if isinstance(value, datetime):
        return {"__sql_type__": "datetime", "iso8601": value.isoformat()}
    if isinstance(value, date):
        return {"__sql_type__": "date", "iso8601": value.isoformat()}
    if isinstance(value, time):
        return {"__sql_type__": "time", "iso8601": value.isoformat()}
    if isinstance(value, Decimal):
        return {"__sql_type__": "decimal", "value": str(value)}
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"__sql_type__": "bytes-base64", "value": base64.b64encode(bytes(value)).decode("ascii")}
    if isinstance(value, uuid.UUID):
        return {"__sql_type__": "uuid", "value": str(value)}
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return {"__sql_type__": type(value).__name__, "value": str(value)}


def _canonical_hash(document: dict) -> str:
    encoded = json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _table_schema(table) -> dict:
    return {
        "primary_key": [column.name for column in table.primary_key.columns],
        "columns": [{"name": column.name, "type": str(column.type), "nullable": bool(column.nullable)} for column in table.columns],
        "foreign_keys": [{"columns": list(constraint.column_keys), "references_table": constraint.referred_table.name,
                          "references_columns": [element.column.name for element in constraint.elements]} for constraint in table.foreign_key_constraints],
        "unique_constraints": [{"name": constraint.name, "columns": [column.name for column in constraint.columns]} for constraint in table.constraints if isinstance(constraint, UniqueConstraint)],
        "checks": [str(constraint.sqltext) for constraint in table.constraints if isinstance(constraint, CheckConstraint)],
    }


def _plan(engine: Engine) -> list[dict]:
    metadata = MetaData()
    metadata.reflect(bind=engine)
    plan = []
    with engine.connect() as connection:
        for table in sorted(metadata.sorted_tables, key=lambda item: item.name):
            schema = _table_schema(table)
            count = connection.execute(select(func.count()).select_from(table)).scalar_one()
            plan.append({"table": table.name, "rows": int(count), **schema})
    return plan


def preview_sql_snapshot(engine: Engine) -> list[dict]:
    """Return schema and row counts without connecting to or changing MongoDB."""
    return _plan(engine)


def _stable_id(table, row: dict) -> str:
    primary_keys = [column.name for column in table.primary_key.columns]
    if not primary_keys:
        return _canonical_hash(row)
    values = [row.get(key) for key in primary_keys]
    if len(values) == 1 and isinstance(values[0], (str, int)):
        return str(values[0])
    return "|".join(f"{key}={json.dumps(_json_safe(value), sort_keys=True, separators=(',', ':'))}" for key, value in zip(primary_keys, values))


def snapshot_to_mongodb(*, engine: Engine, mongo_uri: str, source_database: str,
                        target_database: str, legacy_state: dict, batch_size: int = BATCH_SIZE) -> dict:
    """Copy every reflected SQL table and the legacy state into run-scoped collections.

    A successful return means collection counts and canonical row checksums match.
    The source database is read-only from this function's perspective.
    """
    if not isinstance(mongo_uri, str) or not mongo_uri.startswith(("mongodb://", "mongodb+srv://")):
        raise ValueError("Configure a valid MONGODB_URI in the environment before writing a snapshot")
    if not isinstance(target_database, str) or not target_database.strip():
        raise ValueError("MONGODB_MIGRATION_DATABASE must be set")
    if not isinstance(legacy_state, dict):
        raise ValueError("Legacy state must be a JSON object")
    from pymongo import MongoClient
    from pymongo.errors import PyMongoError

    run_id = uuid.uuid4().hex
    client = MongoClient(mongo_uri, appname="FyyApik-Migration", serverSelectionTimeoutMS=5000, connectTimeoutMS=5000, retryWrites=True, w="majority")
    try:
        client.admin.command("ping")
        target = client[target_database]
        run_collection = target["migration_runs"]
        run_collection.insert_one({
            "_id": run_id,
            "state": "writing",
            "source_database": source_database,
            "started_at": datetime.utcnow().isoformat(timespec="seconds") + "Z",
            "tables": [],
        })
        metadata = MetaData()
        metadata.reflect(bind=engine)
        manifest = []
        for table in sorted(metadata.sorted_tables, key=lambda item: item.name):
            name = re.sub(r"[^a-zA-Z0-9_]", "_", table.name)[:45]
            collection_name = f"r_{run_id[:12]}_{name}"
            collection = target[collection_name]
            primary_keys = [column.name for column in table.primary_key.columns]
            statement = select(table)
            if primary_keys:
                statement = statement.order_by(*[table.c[key] for key in primary_keys])
            source_hashes = []
            row_count = 0
            batch = []
            with engine.connect() as connection:
                result = connection.execution_options(stream_results=True).execute(statement).mappings()
                for record in result:
                    row = {key: _json_safe(value) for key, value in dict(record).items()}
                    document = {"_id": _stable_id(table, row), **row}
                    source_hashes.append(_canonical_hash(document))
                    batch.append(document)
                    row_count += 1
                    if len(batch) >= batch_size:
                        collection.insert_many(batch, ordered=True)
                        batch.clear()
                if batch:
                    collection.insert_many(batch, ordered=True)
            source_hash = hashlib.sha256("".join(sorted(source_hashes)).encode("ascii")).hexdigest()
            target_hashes = [_canonical_hash(doc) for doc in collection.find({}, {"_id": 1, **{col.name: 1 for col in table.columns}})]
            target_hash = hashlib.sha256("".join(sorted(target_hashes)).encode("ascii")).hexdigest()
            target_count = collection.count_documents({})
            verified = row_count == target_count and source_hash == target_hash
            table_manifest = {
                "table": table.name, "collection": collection_name, "rows": row_count,
                "target_rows": target_count, **_table_schema(table),
                "sha256": source_hash, "verified": verified,
            }
            manifest.append(table_manifest)
            run_collection.update_one({"_id": run_id}, {"$push": {"tables": table_manifest}})
            if not verified:
                run_collection.update_one({"_id": run_id}, {"$set": {"state": "verification_failed"}})
                raise RuntimeError("Snapshot verification failed; source data was not modified")

        legacy_collection_name = f"r_{run_id[:12]}_legacy_state"
        legacy_document = {"_id": "application_state", "data": _json_safe(legacy_state)}
        target[legacy_collection_name].insert_one(legacy_document)
        legacy_source_hash = _canonical_hash(legacy_document)
        legacy_saved = target[legacy_collection_name].find_one({"_id": "application_state"})
        legacy_verified = legacy_saved is not None and _canonical_hash(legacy_saved) == legacy_source_hash
        if not legacy_verified:
            run_collection.update_one({"_id": run_id}, {"$set": {"state": "verification_failed"}})
            raise RuntimeError("Legacy state snapshot verification failed; source data was not modified")
        run_collection.update_one({"_id": run_id}, {"$set": {
            "state": "verified_snapshot",
            "legacy_state_collection": legacy_collection_name,
            "legacy_state_sha256": legacy_source_hash,
            "legacy_state_verified": True,
            "completed_at": datetime.utcnow().isoformat(timespec="seconds") + "Z",
        }})
        return {"run_id": run_id, "state": "verified_snapshot", "tables": manifest,
                "legacy_state_collection": legacy_collection_name, "legacy_state_verified": True}
    except PyMongoError:
        # Keep diagnostics generic; exception text can include connection details.
        try:
            client[target_database]["migration_runs"].update_one({"_id": run_id}, {"$set": {"state": "failed"}})
        except Exception:
            pass
        raise RuntimeError("MongoDB snapshot failed. Check the Atlas URI and network access; no SQL source rows were changed") from None
    finally:
        client.close()
