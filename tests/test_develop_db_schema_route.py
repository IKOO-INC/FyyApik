import re
import unittest
from unittest.mock import patch

import app as app_module
from mongo_store import MongoStateStore


class FakeCollection:
    def __init__(self, name):
        self.name = name
        self.validator = {"existing": True}
        self.indexes = {}

    def create_index(self, keys, **kwargs):
        self.indexes[kwargs["name"]] = (keys, kwargs)
        return kwargs["name"]


class FakeDatabase:
    def __init__(self):
        self.collections = {"application_state": FakeCollection("application_state")}

    def list_collection_names(self):
        return list(self.collections)

    def create_collection(self, name, **kwargs):
        collection = FakeCollection(name)
        collection.validator = kwargs.get("validator")
        self.collections[name] = collection
        return collection

    def __getitem__(self, name):
        return self.collections[name]


class FakeAdmin:
    def command(self, command):
        if command != "ping":
            raise AssertionError(command)
        return {"ok": 1}


class FakeClient:
    def __init__(self):
        self.admin = FakeAdmin()
        self.database = FakeDatabase()

    def __getitem__(self, _name):
        return self.database


class DeveloperMongoSchemaRouteTests(unittest.TestCase):
    def setUp(self):
        self.old_uri = app_module.app.config.get("MONGODB_URI", "")
        self.old_database = app_module.app.config.get("MONGODB_DATABASE", "fyyapik")
        self.old_testing = app_module.app.config.get("TESTING", False)
        self.uri, self.database_name = "mongodb+srv://schema-route.invalid", "schema_route_test"
        self.key = (self.uri, self.database_name)
        self.fake_client = FakeClient()
        self.store = MongoStateStore(self.uri, self.database_name, client=self.fake_client)
        app_module.app.config.update(TESTING=True, MONGODB_URI=self.uri, MONGODB_DATABASE=self.database_name)
        app_module._MONGO_STORES[self.key] = self.store
        self.ping = patch.object(self.store, "ping", return_value=True)
        self.ping.start()
        self.client = app_module.app.test_client()

    def tearDown(self):
        self.ping.stop()
        app_module._MONGO_STORES.pop(self.key, None)
        app_module.app.config.update(TESTING=self.old_testing, MONGODB_URI=self.old_uri, MONGODB_DATABASE=self.old_database)

    @staticmethod
    def _csrf(response):
        match = re.search(rb'name="_csrf_token" value="([^"]+)"', response.data)
        if not match:
            raise AssertionError("CSRF token missing from schema page")
        return match.group(1).decode()

    def test_schema_route_previews_then_creates_missing_collections_and_indexes(self):
        preview = self.client.get("/develop/db-schema")
        self.assertEqual(preview.status_code, 200)
        self.assertIn(b"Ping Atlas berhasil", preview.data)
        self.assertIn(b"wallets", preview.data)
        self.assertNotIn("wallets", self.fake_client.database.collections)

        response = self.client.post("/develop/db-schema", data={"_csrf_token": self._csrf(preview)})
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"skema selesai", response.data.lower())
        self.assertIn("wallets", self.fake_client.database.collections)
        self.assertTrue(self.fake_client.database["wallets"].indexes)
        self.assertEqual(self.fake_client.database["application_state"].validator, {"existing": True})

        repeat = self.client.post("/develop/db-schema", data={"_csrf_token": self._csrf(response)})
        self.assertEqual(repeat.status_code, 200)
        self.assertIn("0 collection baru".encode(), repeat.data)

    def test_schema_creation_requires_csrf(self):
        response = self.client.post("/develop/db-schema", data={})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(set(self.fake_client.database.collections), {"application_state"})


if __name__ == "__main__":
    unittest.main()
