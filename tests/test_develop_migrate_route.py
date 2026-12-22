import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app as app_module
from mongo_store import MongoStateStore, STATE_DOCUMENT_ID
from tests.test_mongo_store import MemoryCollection, MemoryMongoClient


class DeveloperMongoMigrationRouteTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        self.seed_path = root / "seed.json"
        self.seed_path.write_text(json.dumps({
            "schema_version": 1,
            "users": [{"id": "u1"}],
            "students": [{"id": "s1"}, {"id": "s2"}],
            "transactions": [{"id": "t1"}],
            "announcements": [], "bills": [], "payments": [],
            "topup_requests": [], "savings_transactions": [], "infaq_transactions": [],
        }), encoding="utf-8")
        self.old_seed = app_module.SEED_FILE
        self.old_data = app_module.DATA_FILE
        self.old_uri = app_module.app.config.get("MONGODB_URI", "")
        self.old_database = app_module.app.config.get("MONGODB_DATABASE", "fyyapik")
        self.old_testing = app_module.app.config.get("TESTING", False)
        self.uri = "mongodb+srv://route-test.invalid/fyyapik"
        self.database = "route_test"
        self.key = (self.uri, self.database)
        self.collection = MemoryCollection()
        self.store = MongoStateStore(self.uri, self.database, client=MemoryMongoClient(self.collection))
        app_module.SEED_FILE = self.seed_path
        app_module.DATA_FILE = root / "nonexistent-runtime.json"
        app_module.app.config.update(TESTING=True, MONGODB_URI=self.uri, MONGODB_DATABASE=self.database)
        app_module._MONGO_STORES[self.key] = self.store
        self.ping_patch = patch.object(self.store, "ping", return_value=True)
        self.ping_patch.start()
        self.client = app_module.app.test_client()

    def tearDown(self):
        self.ping_patch.stop()
        app_module._MONGO_STORES.pop(self.key, None)
        app_module.SEED_FILE = self.old_seed
        app_module.DATA_FILE = self.old_data
        app_module.app.config.update(TESTING=self.old_testing, MONGODB_URI=self.old_uri, MONGODB_DATABASE=self.old_database)
        self.temp_dir.cleanup()

    def _csrf(self, response):
        match = re.search(rb'name="_csrf_token" value="([^"]+)"', response.data)
        self.assertIsNotNone(match)
        return match.group(1).decode()

    def test_get_previews_and_post_seeds_json_once_without_login(self):
        preview = self.client.get("/develop/db-migrate")
        self.assertEqual(preview.status_code, 200)
        self.assertIn(b"Koneksi Atlas berhasil", preview.data)
        self.assertIn(b"students</span><span>2", preview.data)
        self.assertEqual(self.collection.documents, {})

        response = self.client.post("/develop/db-migrate", data={"_csrf_token": self._csrf(preview)})
        self.assertEqual(response.status_code, 200)
        self.assertIn("Sukses: JSON dimuat ke Atlas.".encode(), response.data)
        stored = self.collection.documents[STATE_DOCUMENT_ID]
        self.assertEqual(stored["data"]["schema_version"], 2)
        self.assertEqual(len(stored["data"]["students"]), 2)

        repeated = self.client.post("/develop/db-migrate", data={"_csrf_token": self._csrf(response)})
        self.assertEqual(repeated.status_code, 200)
        self.assertIn("Dokumen Atlas sudah ada; tidak ditimpa.".encode(), repeated.data)
        self.assertEqual(len(self.collection.documents[STATE_DOCUMENT_ID]["data"]["students"]), 2)

    def test_existing_atlas_state_is_never_overwritten(self):
        self.collection.insert_one({
            "_id": STATE_DOCUMENT_ID,
            "revision": 9,
            "data": {"schema_version": 2, "users": [], "students": [{"id": "existing"}]},
        })
        preview = self.client.get("/develop/db-migrate")
        self.assertEqual(preview.status_code, 200)
        self.assertIn(b"data yang ada tidak akan ditimpa", preview.data)
        response = self.client.post("/develop/db-migrate", data={"_csrf_token": self._csrf(preview)})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.collection.documents[STATE_DOCUMENT_ID]["data"]["students"], [{"id": "existing"}])
        self.assertEqual(self.collection.documents[STATE_DOCUMENT_ID]["revision"], 9)

    def test_post_requires_csrf(self):
        response = self.client.post("/develop/db-migrate", data={})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.collection.documents, {})


if __name__ == "__main__":
    unittest.main()
