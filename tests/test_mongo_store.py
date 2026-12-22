import unittest
from copy import deepcopy

from pymongo.errors import DuplicateKeyError

from mongo_store import MongoStateStore, MongoStoreUnavailable, MongoWriteConflict, STATE_DOCUMENT_ID
import app as app_module


class MemoryCollection:
    def __init__(self):
        self.documents = {}

    def find_one(self, query):
        document = self.documents.get(query["_id"])
        if document is None:
            return None
        if "revision" in query and document.get("revision") != query["revision"]:
            return None
        return deepcopy(document)

    def insert_one(self, document):
        if document["_id"] in self.documents:
            raise DuplicateKeyError("duplicate")
        self.documents[document["_id"]] = deepcopy(document)

    def find_one_and_update(self, query, update, return_document):
        document = self.find_one(query)
        if document is None:
            return None
        document.update(deepcopy(update["$set"]))
        document["revision"] += update["$inc"]["revision"]
        self.documents[document["_id"]] = document
        return deepcopy(document)

    def delete_many(self, _query):
        count = len(self.documents)
        self.documents.clear()
        return type("DeleteResult", (), {"deleted_count": count})()


class MemoryDatabase:
    def __init__(self, collection):
        self.collection = collection

    def __getitem__(self, _name):
        return self.collection


class MemoryMongoClient:
    def __init__(self, collection):
        self.collection = collection

    def __getitem__(self, _database_name):
        return MemoryDatabase(self.collection)


class MongoStateStoreTests(unittest.TestCase):
    def setUp(self):
        self.collection = MemoryCollection()
        self.store = MongoStateStore(
            "mongodb+srv://user:password@example.invalid/fyyapik",
            "fyyapik",
            client=MemoryMongoClient(self.collection),
        )

    @staticmethod
    def migrate(data):
        data["schema_version"] = 2
        return data

    def test_initializes_seed_once_and_preserves_existing_data(self):
        seed = {"students": [{"id": "S-1"}], "schema_version": 1}
        initial, revision = self.store.load_or_initialize(seed, self.migrate)
        self.assertEqual(revision, 1)
        self.assertEqual(initial["schema_version"], 2)
        initial["students"].append({"id": "S-2"})

        loaded, second_revision = self.store.load_or_initialize({"students": []}, self.migrate)
        self.assertEqual(second_revision, 1)
        self.assertEqual(loaded["students"], [{"id": "S-1"}])
        self.assertEqual(self.collection.documents[STATE_DOCUMENT_ID]["data"]["students"], [{"id": "S-1"}])

    def test_existing_store_document_is_migrated_without_reseeding(self):
        self.collection.insert_one({
            "_id": STATE_DOCUMENT_ID,
            "revision": 7,
            "data": {"schema_version": 1, "students": [{"id": "existing"}]},
        })
        data, revision = self.store.load_or_initialize({"students": [{"id": "seed"}]}, self.migrate)
        self.assertEqual(data["schema_version"], 2)
        self.assertEqual(data["students"], [{"id": "existing"}])
        self.assertEqual(revision, 8)

    def test_compare_and_swap_prevents_lost_updates(self):
        self.store.load_or_initialize({"items": []}, self.migrate)
        first_revision = self.store.save({"items": ["first"], "schema_version": 2}, expected_revision=1)
        self.assertEqual(first_revision, 2)
        with self.assertRaises(MongoWriteConflict):
            self.store.save({"items": ["stale overwrite"], "schema_version": 2}, expected_revision=1)
        data, revision = self.store.load_or_initialize({}, self.migrate)
        self.assertEqual(revision, 2)
        self.assertEqual(data["items"], ["first"])

    def test_invalid_uri_fails_closed(self):
        with self.assertRaises(MongoStoreUnavailable):
            MongoStateStore("postgresql://not-mongo", "fyyapik", client=MemoryMongoClient(self.collection))

    def test_flask_store_uses_request_revision_and_rejects_stale_writes(self):
        previous_uri = app_module.app.config.get("MONGODB_URI", "")
        previous_database = app_module.app.config.get("MONGODB_DATABASE", "fyyapik")
        uri = "mongodb+srv://fixture.invalid/fyyapik"
        key = (uri, "fyyapik")
        app_module.app.config.update(MONGODB_URI=uri, MONGODB_DATABASE="fyyapik")
        app_module._MONGO_STORES[key] = self.store
        try:
            with app_module.app.test_request_context("/"):
                state = app_module.load_db()
                state["test_marker"] = "local-write"
                app_module.save_db(state)
                self.assertEqual(app_module.g._fyyapik_mongo_revision, 2)

            with app_module.app.test_request_context("/"):
                persisted = app_module.load_db()
                self.assertEqual(persisted["test_marker"], "local-write")
                stale = deepcopy(persisted)
                stale["test_marker"] = "stale-write"
                self.store.save({**persisted, "test_marker": "concurrent-write"}, expected_revision=2)
                with self.assertRaises(MongoWriteConflict):
                    app_module.save_db(stale)
        finally:
            app_module.app.config.update(MONGODB_URI=previous_uri, MONGODB_DATABASE=previous_database)
            app_module._MONGO_STORES.pop(key, None)


if __name__ == "__main__":
    unittest.main()
