"""Idempotent MongoDB collection/validator/index plan from current relational models.

This creates the Mongo side's initial schema only. It intentionally does not copy
SQL rows or alter the existing legacy application_state document.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

from sqlalchemy import BigInteger, Boolean, Date, DateTime, Float, Integer, JSON, Numeric, String, Text, Time, UniqueConstraint


@dataclass(frozen=True)
class IndexPlan:
    keys: tuple[tuple[str, int], ...]
    name: str
    unique: bool = False
    partial_filter: dict | None = None


@dataclass(frozen=True)
class CollectionPlan:
    name: str
    validator: dict
    indexes: tuple[IndexPlan, ...]


def _bson_type(sql_type) -> str:
    if isinstance(sql_type, Boolean):
        return "bool"
    if isinstance(sql_type, BigInteger):
        return "long"
    if isinstance(sql_type, Integer):
        return "int"
    if isinstance(sql_type, Numeric):
        return "decimal"
    if isinstance(sql_type, Float):
        return "double"
    if isinstance(sql_type, DateTime):
        return "date"
    if isinstance(sql_type, Date):
        return "date"
    if isinstance(sql_type, Time):
        return "string"
    if isinstance(sql_type, JSON):
        return "object"
    if isinstance(sql_type, (String, Text)):
        return "string"
    return "string"


def _index_name(prefix: str, table_name: str, columns: tuple[str, ...]) -> str:
    base = f"{prefix}_{table_name}_{'_'.join(columns)}"
    safe = re.sub(r"[^a-zA-Z0-9_]+", "_", base).strip("_")
    return safe[:120]


def _unique_index(table_name: str, columns, nullable_by_name, bson_by_name) -> IndexPlan:
    columns = tuple(columns)
    partial = None
    nullable = [name for name in columns if nullable_by_name[name]]
    if nullable:
        # Partial type filters make SQL-style optional unique keys possible without
        # treating multiple BSON null values as duplicates.
        partial = {name: {"$type": bson_by_name[name]} for name in nullable}
    return IndexPlan(
        keys=tuple((name, 1) for name in columns),
        name=_index_name("uq", table_name, columns),
        unique=True,
        partial_filter=partial,
    )


def plan_collections(metadata) -> list[CollectionPlan]:
    """Create approximate BSON validators and relational indexes from SQLAlchemy metadata."""
    plans = []
    for table in metadata.sorted_tables:
        if table.name == "alembic_version":
            continue
        bson_by_name = {column.name: _bson_type(column.type) for column in table.columns}
        nullable_by_name = {column.name: bool(column.nullable) for column in table.columns}
        properties = {}
        required = []
        for column in table.columns:
            bson = bson_by_name[column.name]
            properties[column.name] = {"bsonType": [bson, "null"] if column.nullable else bson}
            if not column.nullable and column.default is None and column.server_default is None:
                required.append(column.name)
        validator = {"$jsonSchema": {
            "bsonType": "object",
            "properties": properties,
            "required": sorted(required),
            "additionalProperties": True,
        }}
        indexes: dict[tuple, IndexPlan] = {}
        primary = tuple(column.name for column in table.primary_key.columns)
        if primary:
            indexes[primary] = _unique_index(table.name, primary, nullable_by_name, bson_by_name)
        for constraint in table.constraints:
            if isinstance(constraint, UniqueConstraint):
                columns = tuple(column.name for column in constraint.columns)
                if columns:
                    indexes[columns] = _unique_index(table.name, columns, nullable_by_name, bson_by_name)
        for index in table.indexes:
            columns = tuple(expression.name for expression in index.expressions if getattr(expression, "name", None))
            if columns:
                if index.unique:
                    indexes[columns] = _unique_index(table.name, columns, nullable_by_name, bson_by_name)
                else:
                    indexes.setdefault(columns, IndexPlan(
                        keys=tuple((name, 1) for name in columns),
                        name=_index_name("ix", table.name, columns),
                    ))
        for foreign_key in table.foreign_key_constraints:
            columns = tuple(foreign_key.column_keys)
            if columns:
                indexes.setdefault(columns, IndexPlan(
                    keys=tuple((name, 1) for name in columns),
                    name=_index_name("fk", table.name, columns),
                ))
        plans.append(CollectionPlan(
            name=table.name,
            validator=validator,
            indexes=tuple(sorted(indexes.values(), key=lambda item: item.name)),
        ))

    # Existing JSON state remains a document collection and is not replaced.
    plans.append(CollectionPlan(
        name="application_state",
        validator={"$jsonSchema": {
            "bsonType": "object",
            "required": ["_id", "revision", "data"],
            "properties": {
                "_id": {"bsonType": "string"},
                "revision": {"bsonType": ["int", "long"]},
                "data": {"bsonType": "object"},
                "updated_at": {"bsonType": ["date", "string", "object"]},
            },
            "additionalProperties": True,
        }},
        indexes=(),
    ))
    return plans


def ensure_schema(database, metadata, collection_names=None) -> dict:
    """Create missing collections/indexes, optionally restricting work to named collections.

    Existing documents and validators are never replaced. Callers that want to leave
    pre-existing collections completely untouched can pass only collection names
    that do not yet exist.
    """
    plans = plan_collections(metadata)
    if collection_names is not None:
        requested_names = set(collection_names)
        plans = [plan for plan in plans if plan.name in requested_names]
    existing_names = set(database.list_collection_names())
    created = []
    preserved = []
    created_indexes = []
    for plan in plans:
        if plan.name in existing_names:
            collection = database[plan.name]
            preserved.append(plan.name)
        else:
            collection = database.create_collection(
                plan.name,
                validator=plan.validator,
                validationLevel="moderate",
                validationAction="error",
            )
            existing_names.add(plan.name)
            created.append(plan.name)
        for index in plan.indexes:
            kwargs = {"name": index.name, "unique": index.unique}
            if index.partial_filter:
                kwargs["partialFilterExpression"] = index.partial_filter
            collection.create_index(list(index.keys), **kwargs)
            created_indexes.append(index.name)
    return {
        "collection_count": len(plans),
        "created_collections": created,
        "existing_collections_preserved": preserved,
        "indexes_ensured": created_indexes,
    }
