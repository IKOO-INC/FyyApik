"""MongoDB Atlas adapter for the legacy single-document JSON application store.

This adapter is intentionally separate from the SQLAlchemy wallet/ledger schema:
MongoDB is not a drop-in SQLAlchemy DATABASE_URL and does not make the JSON
prototype a production financial ledger.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from typing import Callable, Mapping

from pymongo import MongoClient, ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError


STATE_DOCUMENT_ID = "legacy-app-state"


class MongoStoreError(Exception):
    """Safe base exception for the optional persistent legacy store."""


class MongoStoreUnavailable(MongoStoreError):
    """Atlas connection/configuration failed; do not silently fall back to JSON."""


class MongoWriteConflict(MongoStoreError):
    """Another request changed the shared state after this request read it."""


class MongoStateStore:
    def __init__(self, uri: str, database_name: str, *, client=None):
        if not isinstance(uri, str) or not uri.startswith(("mongodb://", "mongodb+srv://")):
            raise MongoStoreUnavailable("MONGODB_URI must be a valid MongoDB connection URI")
        if not isinstance(database_name, str) or not database_name.strip():
            raise MongoStoreUnavailable("MONGODB_DATABASE must be a non-empty database name")
        try:
            self.client = client or MongoClient(
                uri,
                appname="FyyApik",
                serverSelectionTimeoutMS=4000,
                connectTimeoutMS=4000,
                maxPoolSize=20,
                minPoolSize=0,
                retryWrites=True,
                w="majority",
            )
            self.collection = self.client[database_name]["application_state"]
        except (PyMongoError, ValueError, TypeError):
            raise MongoStoreUnavailable("Could not configure the MongoDB state store") from None

    def read_current(self) -> dict | None:
        """Read the current application-state document without seeding or writing."""
        try:
            document = self.collection.find_one({"_id": STATE_DOCUMENT_ID})
            return deepcopy(document) if document is not None else None
        except (PyMongoError, KeyError, TypeError, ValueError):
            raise MongoStoreUnavailable("MongoDB Atlas could not read application state") from None

    def load_or_initialize(
        self,
        seed: Mapping,
        migrate: Callable[[dict], dict],
    ) -> tuple[dict, int]:
        """Read the shared state, inserting a seed exactly once when absent."""
        try:
            document = self.collection.find_one({"_id": STATE_DOCUMENT_ID})
            if document is not None:
                current = deepcopy(document["data"])
                revision = int(document.get("revision", 1))
                migrated = migrate(deepcopy(current))
                if migrated != current:
                    revision = self.save(migrated, expected_revision=revision)
                    return deepcopy(migrated), revision
                return current, revision

            initial = migrate(deepcopy(dict(seed)))
            document = {
                "_id": STATE_DOCUMENT_ID,
                "revision": 1,
                "data": initial,
                "updated_at": datetime.now(timezone.utc),
            }
            try:
                self.collection.insert_one(document)
                return deepcopy(initial), 1
            except DuplicateKeyError:
                # Simultaneous cold starts may both observe no document; the
                # winner's seed is canonical and the loser reads it.
                winner = self.collection.find_one({"_id": STATE_DOCUMENT_ID})
                if winner is None:
                    raise
                return deepcopy(winner["data"]), int(winner.get("revision", 1))
        except MongoStoreError:
            raise
        except (PyMongoError, KeyError, TypeError, ValueError):
            raise MongoStoreUnavailable("MongoDB Atlas could not read or initialize application state") from None

    def save(self, data: Mapping, expected_revision: int | None = None) -> int:
        """Persist the state; request-scoped saves use optimistic concurrency."""
        if not isinstance(data, Mapping):
            raise MongoStoreError("Application state must be a mapping")
        query = {"_id": STATE_DOCUMENT_ID}
        if expected_revision is not None:
            query["revision"] = int(expected_revision)
        update = {
            "$set": {"data": deepcopy(dict(data)), "updated_at": datetime.now(timezone.utc)},
            "$inc": {"revision": 1},
        }
        try:
            updated = self.collection.find_one_and_update(
                query,
                update,
                return_document=ReturnDocument.AFTER,
            )
            if updated is None:
                if expected_revision is not None:
                    raise MongoWriteConflict("Application data changed concurrently; reload before retrying")
                raise MongoStoreUnavailable("MongoDB application state is not initialized")
            return int(updated["revision"])
        except MongoStoreError:
            raise
        except (PyMongoError, KeyError, TypeError, ValueError):
            raise MongoStoreUnavailable("MongoDB Atlas could not save application state") from None

    def ping(self) -> bool:
        """Explicit health check; normal requests do not ping Atlas separately."""
        try:
            self.client.admin.command("ping")
            return True
        except PyMongoError:
            raise MongoStoreUnavailable("MongoDB Atlas is unavailable") from None
