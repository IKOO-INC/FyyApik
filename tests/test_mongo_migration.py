import unittest
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import Column, Integer, MetaData, String, Table, create_engine, func, insert, select

from mongo_migration import _json_safe, preview_sql_snapshot, snapshot_to_mongodb


class MongoMigrationStagingTests(unittest.TestCase):
    def test_preview_counts_schema_without_mongo_or_data_writes(self):
        engine = create_engine("sqlite://")
        metadata = MetaData()
        users = Table("users", metadata,
            Column("id", Integer, primary_key=True),
            Column("email", String(80), nullable=False),
        )
        metadata.create_all(engine)
        with engine.begin() as connection:
            connection.execute(insert(users), [{"id": 1, "email": "a@example.test"}, {"id": 2, "email": "b@example.test"}])
        plan = preview_sql_snapshot(engine)
        self.assertEqual(plan[0]["table"], "users")
        self.assertEqual(plan[0]["rows"], 2)
        self.assertEqual(plan[0]["primary_key"], ["id"])
        with engine.connect() as connection:
            self.assertEqual(connection.execute(select(func.count()).select_from(users)).scalar_one(), 2)
        engine.dispose()

    def test_serializer_preserves_temporal_and_decimal_types_explicitly(self):
        moment = datetime(2026, 12, 21, 12, 30, tzinfo=timezone.utc)
        self.assertEqual(_json_safe(moment), {"__sql_type__": "datetime", "iso8601": moment.isoformat()})
        self.assertEqual(_json_safe(Decimal("10.20")), {"__sql_type__": "decimal", "value": "10.20"})

    def test_snapshot_refuses_to_write_without_a_configured_mongodb_uri(self):
        engine = create_engine("sqlite://")
        with self.assertRaisesRegex(ValueError, "MONGODB_URI"):
            snapshot_to_mongodb(engine=engine, mongo_uri="", source_database="sqlite", target_database="stage", legacy_state={})
        engine.dispose()


if __name__ == "__main__":
    unittest.main()
