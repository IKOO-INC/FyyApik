"""Deterministic, idempotent demo seeding for empty Mongo domain collections."""
from __future__ import annotations

from datetime import date, datetime, time, timezone
from decimal import Decimal
import re
import uuid

from sqlalchemy import BigInteger, Boolean, CheckConstraint, Date, DateTime, Float, Integer, JSON, Numeric, String, Text, Time
from werkzeug.security import generate_password_hash


def _allowed_values(table, column_name):
    values = []
    pattern = re.compile(rf"(?:\"{re.escape(column_name)}\"|{re.escape(column_name)})\s+IN\s*\(([^)]*)\)", re.IGNORECASE)
    for constraint in table.constraints:
        if not isinstance(constraint, CheckConstraint):
            continue
        match = pattern.search(str(constraint.sqltext))
        if match:
            values.extend(re.findall(r"['\"]([^'\"]+)['\"]", match.group(1)))
    return values


def _column_default(column):
    default = column.default
    if default is None:
        return None
    value = default.arg
    if not callable(value):
        return value
    try:
        return value()
    except TypeError:
        try:
            return value(None)
        except Exception:
            return None
    except Exception:
        return None


def _sample_value(table, column):
    name = column.name
    table_name = table.name
    sql_type = column.type
    if name == "id":
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"fyyapik-demo-seed:{table_name}"))
    default = _column_default(column)
    if default is not None:
        return default
    if isinstance(sql_type, Boolean):
        return name in {"is_system", "published"}
    if isinstance(sql_type, BigInteger):
        if name in {"balance_minor", "savings_balance"}:
            return 100000
        if name in {"debit_minor", "amount_minor", "unit_price_minor", "subtotal_minor"}:
            return 10000
        if name in {"daily_limit_minor", "weekly_limit_minor", "per_transaction_limit_minor"}:
            return 85000
        if name == "session_version":
            return 0
        if name == "stock_quantity":
            return 10
        if name in {"quantity", "quantity_delta"}:
            return 1
        if name == "credit_minor":
            return 0
        if name.endswith("_minor"):
            return 10000
        return 1
    if isinstance(sql_type, Integer):
        if name == "session_version":
            return 0
        if name in {"stock_quantity", "balance", "savings_balance"}:
            return 10
        if name in {"quantity", "quantity_delta"}:
            return 1
        if name in {"debit_minor", "amount_minor", "unit_price_minor", "subtotal_minor"}:
            return 10000
        if name == "credit_minor":
            return 0
        if name.endswith("_minor"):
            return 10000
        return 1
    if isinstance(sql_type, Numeric):
        return Decimal("10000")
    if isinstance(sql_type, Float):
        return 1.0
    if isinstance(sql_type, DateTime):
        return datetime.now(timezone.utc)
    if isinstance(sql_type, Date):
        return datetime.now(timezone.utc)
    if isinstance(sql_type, Time):
        return time(9, 0)
    if isinstance(sql_type, JSON):
        return [] if any(word in name for word in ("list", "items", "permissions")) else {}
    if isinstance(sql_type, (String, Text)):
        allowed = _allowed_values(table, name)
        if allowed:
            return allowed[0]
        if name in {"email"}:
            return f"dev-{table_name}@example.test"
        if name == "password_hash":
            return generate_password_hash("DevOnly-ChangeMe-2026!")
        if name == "currency":
            return "IDR"
        if name == "timezone":
            return "Asia/Jakarta"
        if name == "status":
            return "active"
        if name in {"name", "full_name", "display_name", "title"}:
            return {
                "organizations": "Demo Foundation",
                "schools": "Demo School",
                "users": "Demo Administrator",
                "students": "Demo Student",
                "business_units": "Demo Canteen",
                "products": "Demo Product",
            }.get(table_name, f"Demo {table_name.replace('_', ' ').title()}")
        if name == "slug":
            return f"dev-{table_name.replace('_', '-')}-001"
        if name in {"code", "role_key", "relationship", "category", "pos_mode", "kind", "source", "reason", "account_type", "scope"}:
            return f"dev_{table_name}_{name}"
        if name in {"description", "memo", "decision_note"}:
            return f"Development fixture for {table_name}"
        if name in {"reference", "payment_reference", "idempotency_key", "request_fingerprint", "sku", "barcode"}:
            return f"DEV-{table_name.upper()}-001"
        if name in {"student_number", "national_student_number"}:
            return "DEV-STUDENT-001"
        if name == "password":
            return "DevOnly-ChangeMe-2026!"
        max_length = getattr(sql_type, "length", None)
        value = f"dev_{table_name}_{name}"
        return value[:max_length] if max_length else value
    return f"dev_{table_name}_{name}"


def _existing_seed_row(database, table_name):
    try:
        return database[table_name].find_one({})
    except Exception:
        return None


def seed_empty_collections(database, metadata) -> dict:
    """Insert one linked demo document into each empty relational collection.

    Existing documents are never changed. The deterministic `_id` makes retries safe;
    a partial run can be re-submitted and will fill only collections still empty.
    """
    seeded_rows = {}
    seeded_collections = []
    existing_collections = []
    for table in metadata.sorted_tables:
        if table.name == "alembic_version":
            continue
        collection = database[table.name]
        existing = collection.find_one({})
        if existing is not None:
            seeded_rows[table.name] = existing
            existing_collections.append(table.name)
            continue

        row = {}
        for column in table.columns:
            if column.name == "id":
                row[column.name] = _sample_value(table, column)
            elif column.nullable:
                default = _column_default(column)
                if default is not None:
                    row[column.name] = default
            else:
                row[column.name] = _sample_value(table, column)

        # Populate relationship keys from actual or earlier fixtures. Composite
        # foreign keys are mapped together from one remote row so tenant-scoped
        # pairs (such as school_id + organization_id) remain internally consistent.
        role_is_global = table.name == "roles" and row.get("scope") in {"global", "platform"}
        for constraint in table.foreign_key_constraints:
            elements = list(constraint.elements)
            remote_table = elements[0].column.table.name if elements else None
            remote_row = seeded_rows.get(remote_table) or _existing_seed_row(database, remote_table)
            for element in elements:
                local_name = element.parent.name
                if role_is_global and table.c[local_name].nullable:
                    row.pop(local_name, None)
                    continue
                remote_name = element.column.name
                if remote_row is not None and remote_name in remote_row:
                    row[local_name] = remote_row[remote_name]
                elif not table.c[local_name].nullable:
                    row[local_name] = _sample_value(element.column.table, element.column)

        # A journal line must be one-sided: a debit or a credit, never both/neither.
        if table.name == "journal_lines":
            row["debit_minor"], row["credit_minor"] = 10000, 0

        # Keep composite primary keys stable across retries too.
        primary_names = [column.name for column in table.primary_key.columns]
        stable_id = row.get("id") or "dev-seed-" + table.name + "-" + "-".join(str(row.get(name, "x")) for name in primary_names)
        document = {"_id": str(stable_id), **row}
        try:
            collection.insert_one(document)
            seeded_rows[table.name] = document
            seeded_collections.append(table.name)
        except Exception:
            # A concurrent operator run may have inserted the same deterministic row.
            winner = collection.find_one({})
            if winner is None:
                raise
            seeded_rows[table.name] = winner
            existing_collections.append(table.name)

    return {
        "seeded_collections": seeded_collections,
        "existing_collections_preserved": existing_collections,
        "seeded_count": len(seeded_collections),
        "preserved_count": len(existing_collections),
    }
