import unittest

from app import db
from mongo_schema import ensure_schema, plan_collections


class FakeCollection:
    def __init__(self, name, validator=None):
        self.name = name
        self.validator = validator
        self.indexes = {}

    def create_index(self, keys, **kwargs):
        self.indexes[kwargs["name"]] = {"keys": keys, **kwargs}
        return kwargs["name"]


class FakeDatabase:
    def __init__(self, existing=()):
        self.collections = {name: FakeCollection(name, {"preexisting": True}) for name in existing}
        self.create_calls = []

    def list_collection_names(self):
        return list(self.collections)

    def create_collection(self, name, **kwargs):
        self.create_calls.append((name, kwargs))
        collection = FakeCollection(name, kwargs.get("validator"))
        self.collections[name] = collection
        return collection

    def __getitem__(self, name):
        return self.collections[name]


class MongoSchemaTests(unittest.TestCase):
    def test_plan_contains_domain_collections_validators_and_indexes(self):
        plans = plan_collections(db.metadata)
        by_name = {plan.name: plan for plan in plans}
        self.assertIn("application_state", by_name)
        self.assertIn("wallets", by_name)
        self.assertIn("sale_refunds", by_name)
        self.assertNotIn("alembic_version", by_name)
        wallet = by_name["wallets"]
        self.assertEqual(wallet.validator["$jsonSchema"]["bsonType"], "object")
        self.assertIn("balance_minor", wallet.validator["$jsonSchema"]["properties"])
        self.assertTrue(any(index.unique for index in wallet.indexes))

    def test_schema_creation_is_non_destructive_and_idempotent(self):
        database = FakeDatabase(existing={"application_state"})
        original_validator = database["application_state"].validator
        first = ensure_schema(database, db.metadata)
        self.assertIn("application_state", first["existing_collections_preserved"])
        self.assertEqual(database["application_state"].validator, original_validator)
        self.assertIn("wallets", first["created_collections"])
        self.assertTrue(database["wallets"].validator["$jsonSchema"])
        self.assertTrue(database["wallets"].indexes)

        second = ensure_schema(database, db.metadata)
        self.assertEqual(second["created_collections"], [])
        self.assertIn("application_state", second["existing_collections_preserved"])
        self.assertEqual(len(database.create_calls), first["collection_count"] - 1)


if __name__ == "__main__":
    unittest.main()
