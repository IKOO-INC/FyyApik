import re
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine, event, insert

import app as app_module
from mongo_store import MongoStateStore, STATE_DOCUMENT_ID


class FakeCollection:
    def __init__(self, name, validator=None, on_write=None):
        self.name = name
        self.on_write = on_write
        self.validator = validator
        self.documents = []
        self.indexes = {}

    def find_one(self, query=None):
        query = query or {}
        return next((doc for doc in self.documents if all(doc.get(key) == value for key, value in query.items())), None)

    def insert_one(self, document):
        if self.find_one({"_id": document["_id"]}) is not None:
            raise RuntimeError("duplicate _id")
        self.documents.append(dict(document))
        if self.on_write:
            self.on_write(self.name, self)

    def create_index(self, keys, **kwargs):
        self.indexes[kwargs["name"]] = (keys, kwargs)
        return kwargs["name"]


class FakeDatabase:
    def __init__(self):
        self.collections = {}
        self.handles = {}
        self.create_collection("application_state")

    def _mark_written(self, name, collection):
        self.collections[name] = collection

    def list_collection_names(self):
        return list(self.collections)

    def create_collection(self, name, **kwargs):
        collection = self.collections.get(name) or self.handles.get(name)
        if collection is None:
            collection = FakeCollection(name, kwargs.get("validator"), self._mark_written)
        self.collections[name] = collection
        self.handles[name] = collection
        return collection

    def __getitem__(self, name):
        if name not in self.handles:
            self.handles[name] = FakeCollection(name, on_write=self._mark_written)
        return self.handles[name]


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


class DeveloperMongoSeedRouteTests(unittest.TestCase):
    def setUp(self):
        self.old_uri = app_module.app.config.get("MONGODB_URI", "")
        self.old_database = app_module.app.config.get("MONGODB_DATABASE", "fyyapik")
        self.old_testing = app_module.app.config.get("TESTING", False)
        self.uri, self.database_name = "mongodb+srv://seed-route.invalid", "seed_route_test"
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
            raise AssertionError("CSRF token missing from seed page")
        return match.group(1).decode()

    def test_seed_preview_post_populates_empty_collections_and_legacy_login_fixture(self):
        preview = self.client.get("/develop/db-seed")
        self.assertEqual(preview.status_code, 200)
        self.assertIn(b"collection kosong", preview.data)
        self.assertEqual(self.fake_client.database["application_state"].documents, [])
        self.assertNotIn("users", self.fake_client.database.collections)

        response = self.client.post("/develop/db-seed", data={"_csrf_token": self._csrf(preview)})
        self.assertEqual(response.status_code, 200, response.data.decode())
        self.assertIn(b"Seed selesai", response.data)
        collections = self.fake_client.database.collections
        self.assertEqual(len(collections), 29)
        self.assertTrue(all(collection.documents for collection in collections.values()))
        # Treat each generated fixture as a SQL row to verify check constraints,
        # required fields, and relational links still match the source metadata.
        engine = create_engine("sqlite:///:memory:")
        @event.listens_for(engine, "connect")
        def enable_foreign_keys(connection, _record):
            connection.execute("PRAGMA foreign_keys=ON")
        app_module.db.metadata.create_all(engine)
        with engine.begin() as connection:
            for table in app_module.db.metadata.sorted_tables:
                if table.name == "alembic_version":
                    continue
                document = collections[table.name].documents[0]
                row = {key: value for key, value in document.items() if key != "_id"}
                connection.execute(insert(table).values(**row))
        state_doc = collections["application_state"].find_one({"_id": STATE_DOCUMENT_ID})
        demo_users = state_doc["data"]["users"]
        self.assertTrue(any(user["username"] == "admin" and user["role"] == "admin" for user in demo_users))
        self.assertTrue(any(user["username"] == "siswa01" and user["role"] == "nasabah" for user in demo_users))
        login_page = self.client.get("/")
        login = self.client.post("/", data={
            "_csrf_token": self._csrf(login_page),
            "username": "siswa01",
            "password": "siswa123",
        })
        self.assertEqual(login.status_code, 302)
        self.assertIn("/siswa", login.headers["Location"])

        # Re-running is safe: one deterministic document per collection and the state stays unchanged.
        snapshot = {name: list(collection.documents) for name, collection in collections.items()}
        repeat_preview = self.client.get("/develop/db-seed")
        repeat = self.client.post("/develop/db-seed", data={"_csrf_token": self._csrf(repeat_preview)})
        self.assertEqual(repeat.status_code, 200)
        self.assertEqual({name: collection.documents for name, collection in collections.items()}, snapshot)

    def test_seed_post_requires_csrf(self):
        response = self.client.post("/develop/db-seed", data={})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.fake_client.database.collections["application_state"].documents, [])

    def test_seed_skips_populated_collection_without_changing_its_schema_or_document(self):
        users = self.fake_client.database.create_collection("users", validator={"custom": "validator"})
        users.insert_one({"_id": "preexisting-user", "id": "existing-id", "email": "keep@example.test"})
        preview = self.client.get("/develop/db-seed")
        response = self.client.post("/develop/db-seed", data={"_csrf_token": self._csrf(preview)})
        self.assertEqual(response.status_code, 200, response.data.decode())
        self.assertEqual(users.documents, [{"_id": "preexisting-user", "id": "existing-id", "email": "keep@example.test"}])
        self.assertEqual(users.validator, {"custom": "validator"})
        self.assertEqual(users.indexes, {})

    def test_existing_application_state_is_preserved(self):
        self.fake_client.database["application_state"].insert_one({
            "_id": STATE_DOCUMENT_ID,
            "revision": 4,
            "data": {"schema_version": 2, "users": [], "custom": "keep"},
        })
        preview = self.client.get("/develop/db-seed")
        response = self.client.post("/develop/db-seed", data={"_csrf_token": self._csrf(preview)})
        self.assertEqual(response.status_code, 200, response.data.decode())
        state_doc = self.fake_client.database["application_state"].find_one({"_id": STATE_DOCUMENT_ID})
        self.assertEqual(state_doc["data"]["custom"], "keep")
        self.assertEqual(state_doc["revision"], 4)


if __name__ == "__main__":
    unittest.main()
