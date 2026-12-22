import unittest
from copy import deepcopy
from app import app, load_db, _MONGO_STORES
from mongo_store import MongoStateStore, STATE_DOCUMENT_ID


class FakeCollection:
    def __init__(self):
        self.documents = {}

    def find_one(self, query):
        for document in self.documents.values():
            if all(document.get(key) == value for key, value in query.items()):
                return deepcopy(document)
        return None

    def insert_one(self, document):
        self.documents[document["_id"]] = deepcopy(document)

    def find_one_and_update(self, query, update, return_document):
        current = self.find_one(query)
        if current is None:
            return None
        current.update(deepcopy(update["$set"]))
        for key, value in update.get("$inc", {}).items():
            current[key] = current.get(key, 0) + value
        self.documents[current["_id"]] = current
        return deepcopy(current)

    def delete_many(self, query):
        if not query:
            deleted = len(self.documents)
            self.documents.clear()
            return type("DeleteResult", (), {"deleted_count": deleted})()
        for key, document in list(self.documents.items()):
            if all(document.get(field) == value for field, value in query.items()):
                del self.documents[key]
        return type("DeleteResult", (), {"deleted_count": 1})()


class FakeDatabase:
    def __init__(self):
        self.collections = {}

    def __getitem__(self, name):
        return self.collections.setdefault(name, FakeCollection())


class FakeClient:
    def __init__(self):
        self.database = FakeDatabase()

    def __getitem__(self, _name):
        return self.database


class FreshStartMigrationTests(unittest.TestCase):
    def test_first_read_preserves_existing_state_and_relational_collections(self):
        uri, database_name = "mongodb+srv://fresh-start.invalid", "fresh_start_test"
        key = (uri, database_name)
        fake_client = FakeClient()
        store = MongoStateStore(uri, database_name, client=fake_client)
        app_state = fake_client.database["application_state"]
        app_state.insert_one({
            "_id": STATE_DOCUMENT_ID,
            "revision": 7,
            "data": {"schema_version": 2, "users": [{"username": "old"}], "students": [{"id": "old"}]},
        })
        old_users = fake_client.database["users"]
        old_users.insert_one({"_id": "old-user", "email": "old@example.test"})

        old_uri = app.config.get("MONGODB_URI", "")
        old_database = app.config.get("MONGODB_DATABASE", "fyyapik")
        old_testing = app.config.get("TESTING", False)
        app.config.update(TESTING=True, MONGODB_URI=uri, MONGODB_DATABASE=database_name)
        _MONGO_STORES[key] = store
        try:
            with app.test_request_context("/"):
                state = load_db()
            self.assertEqual(state["schema_version"], 3)
            self.assertEqual(state["users"], [{"username": "old"}])
            self.assertEqual(state["students"], [{"id": "old"}])
            self.assertEqual(state["bumm_clients"], [])
            self.assertEqual(old_users.documents["old-user"]["email"], "old@example.test")
            self.assertEqual(app_state.find_one({"_id": STATE_DOCUMENT_ID})["revision"], 8)
        finally:
            _MONGO_STORES.pop(key, None)
            app.config.update(TESTING=old_testing, MONGODB_URI=old_uri, MONGODB_DATABASE=old_database)


if __name__ == "__main__":
    unittest.main()
