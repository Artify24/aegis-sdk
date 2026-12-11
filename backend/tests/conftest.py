"""Pytest fixtures and faithful async in-memory Motor double for backend approval tests."""

from __future__ import annotations

import asyncio
import base64
import copy
from datetime import datetime, timezone
import os
import re
import sys
from pathlib import Path
from typing import Any, Optional

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

_TEST_PRIV_KEY = Ed25519PrivateKey.generate()
TEST_APPROVAL_KEY_ID = "test-ed25519-k1"
TEST_APPROVAL_PRIVATE_KEY_B64U = base64.urlsafe_b64encode(
    _TEST_PRIV_KEY.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
).decode("ascii").rstrip("=")
TEST_APPROVAL_PUBLIC_KEY_B64U = base64.urlsafe_b64encode(
    _TEST_PRIV_KEY.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
).decode("ascii").rstrip("=")

os.environ.setdefault("JWT_SECRET", "test-jwt-secret-key-for-backend-tests-only")
os.environ.setdefault("MONGODB_URL", "mongodb://localhost:27017")
os.environ.setdefault("DATABASE_NAME", "aegis_cloud_test")
os.environ.setdefault("APPROVAL_RECEIPT_KEY_ID", TEST_APPROVAL_KEY_ID)
os.environ.setdefault("APPROVAL_RECEIPT_PRIVATE_KEY", TEST_APPROVAL_PRIVATE_KEY_B64U)


def _norm_dt(val: Any) -> Any:
    if isinstance(val, datetime):
        return val.replace(tzinfo=timezone.utc) if val.tzinfo is None else val.astimezone(timezone.utc)
    return val


def _get_nested(doc: dict[str, Any], key: str) -> Any:
    cur: Any = doc
    for part in key.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _match_op(actual: Any, cond: dict[str, Any]) -> bool:
    for op, expected in cond.items():
        if op == "$gt":
            if actual is None or not (_norm_dt(actual) > _norm_dt(expected)):
                return False
        elif op == "$gte":
            if actual is None or not (_norm_dt(actual) >= _norm_dt(expected)):
                return False
        elif op == "$lt":
            if actual is None or not (_norm_dt(actual) < _norm_dt(expected)):
                return False
        elif op == "$lte":
            if actual is None or not (_norm_dt(actual) <= _norm_dt(expected)):
                return False
        elif op == "$in":
            if actual not in expected:
                return False
        elif op == "$nin":
            if actual in expected:
                return False
        elif op == "$ne":
            if actual == expected:
                return False
        elif op == "$regex":
            flags = re.IGNORECASE if "i" in str(cond.get("$options", "")) else 0
            if actual is None or not re.search(expected, str(actual), flags=flags):
                return False
        elif op == "$options":
            continue
        else:
            raise ValueError(f"Unsupported fake query operator: {op}")
    return True


def _matches(doc: dict[str, Any], query: dict[str, Any]) -> bool:
    for k, v in query.items():
        if k == "$or":
            if not any(_matches(doc, sub) for sub in v):
                return False
            continue
        actual = _get_nested(doc, k)
        if isinstance(v, dict):
            if not _match_op(actual, v):
                return False
        elif _norm_dt(actual) != _norm_dt(v):
            return False
    return True


class _FakeInsertResult:
    def __init__(self, inserted_id: Any):
        self.inserted_id = inserted_id


class _FakeUpdateResult:
    def __init__(self, matched_count: int, modified_count: int):
        self.matched_count = matched_count
        self.modified_count = modified_count


class _FakeCursor:
    def __init__(self, docs: list[dict[str, Any]]):
        self._docs = docs
        self._idx = 0

    def sort(self, key: str, direction: int = 1) -> "_FakeCursor":
        def _sort_key(d: dict[str, Any]):
            val = _get_nested(d, key)
            if isinstance(val, datetime):
                return _norm_dt(val).timestamp()
            return (0, val) if val is not None else (1, "")

        self._docs.sort(key=_sort_key, reverse=(direction < 0))
        return self

    def skip(self, n: int) -> "_FakeCursor":
        self._docs = self._docs[n:]
        return self

    def limit(self, n: int) -> "_FakeCursor":
        self._docs = self._docs[:n]
        return self

    async def to_list(self, length: Optional[int] = None) -> list[dict[str, Any]]:
        if length is None:
            return [copy.deepcopy(d) for d in self._docs]
        return [copy.deepcopy(d) for d in self._docs[:length]]

    def __aiter__(self):
        self._idx = 0
        return self

    async def __anext__(self) -> dict[str, Any]:
        if self._idx >= len(self._docs):
            raise StopAsyncIteration
        item = copy.deepcopy(self._docs[self._idx])
        self._idx += 1
        return item


class FakeCollection:
    """In-memory async collection enforcing unique indexes and atomic single-doc transitions."""

    def __init__(self, name: str):
        self.name = name
        self._docs: list[dict[str, Any]] = []
        self._unique_indexes: list[tuple[str, ...]] = []
        self._lock = asyncio.Lock()

    async def create_index(self, keys: Any, unique: bool = False, **kwargs: Any) -> str:
        if unique:
            if isinstance(keys, str):
                fields = (keys,)
            else:
                fields = tuple(k[0] for k in keys)
            if fields not in self._unique_indexes:
                self._unique_indexes.append(fields)
        return str(keys)

    def _check_unique(self, doc: dict[str, Any]) -> None:
        for fields in self._unique_indexes:
            vals = tuple(_get_nested(doc, f) for f in fields)
            if any(v is None for v in vals):
                continue
            for existing in self._docs:
                if tuple(_get_nested(existing, f) for f in fields) == vals:
                    raise DuplicateKeyError(f"Duplicate key for unique index {fields}")

    async def insert_one(self, doc: dict[str, Any]) -> _FakeInsertResult:
        async with self._lock:
            stored = copy.deepcopy(doc)
            self._check_unique(stored)
            self._docs.append(stored)
            return _FakeInsertResult(stored.get("_id"))

    async def find_one(self, query: dict[str, Any]) -> Optional[dict[str, Any]]:
        async with self._lock:
            for d in self._docs:
                if _matches(d, query):
                    return copy.deepcopy(d)
            return None

    def find(self, query: Optional[dict[str, Any]] = None) -> _FakeCursor:
        q = query or {}
        matched = [copy.deepcopy(d) for d in self._docs if _matches(d, q)]
        return _FakeCursor(matched)

    async def count_documents(self, query: dict[str, Any]) -> int:
        async with self._lock:
            return sum(1 for d in self._docs if _matches(d, query))

    async def update_one(
        self,
        query: dict[str, Any],
        update: dict[str, Any],
        upsert: bool = False,
    ) -> _FakeUpdateResult:
        async with self._lock:
            for d in self._docs:
                if _matches(d, query):
                    for k, v in update.get("$set", {}).items():
                        d[k] = copy.deepcopy(v)
                    res = _FakeUpdateResult(1, 1)
                    res.upserted_id = None
                    return res
            if upsert:
                stored: dict[str, Any] = {}
                for k, v in query.items():
                    if not k.startswith("$") and not isinstance(v, dict) and "." not in k:
                        stored[k] = copy.deepcopy(v)
                for k, v in update.get("$setOnInsert", {}).items():
                    stored[k] = copy.deepcopy(v)
                for k, v in update.get("$set", {}).items():
                    stored[k] = copy.deepcopy(v)
                if "_id" not in stored:
                    stored["_id"] = f"fake_{len(self._docs) + 1}"
                self._docs.append(stored)
                res = _FakeUpdateResult(0, 1)
                res.upserted_id = stored["_id"]
                return res
            res = _FakeUpdateResult(0, 0)
            res.upserted_id = None
            return res

    async def update_many(self, query: dict[str, Any], update: dict[str, Any]) -> _FakeUpdateResult:
        async with self._lock:
            matched = 0
            for d in self._docs:
                if _matches(d, query):
                    matched += 1
                    for k, v in update.get("$set", {}).items():
                        d[k] = copy.deepcopy(v)
            return _FakeUpdateResult(matched, matched)

    async def delete_one(self, query: dict[str, Any]):
        async with self._lock:
            for idx, d in enumerate(self._docs):
                if _matches(d, query):
                    self._docs.pop(idx)
                    return type("_DelRes", (), {"deleted_count": 1})()
            return type("_DelRes", (), {"deleted_count": 0})()

    async def find_one_and_update(
        self,
        query: dict[str, Any],
        update: dict[str, Any],
        return_document: Any = ReturnDocument.BEFORE,
    ) -> Optional[dict[str, Any]]:
        async with self._lock:
            for d in self._docs:
                if _matches(d, query):
                    before = copy.deepcopy(d)
                    for k, v in update.get("$set", {}).items():
                        d[k] = copy.deepcopy(v)
                    return copy.deepcopy(d) if return_document == ReturnDocument.AFTER else before
            return None


class FakeDatabase:
    def __init__(self):
        self.users = FakeCollection("users")
        self.workspaces = FakeCollection("workspaces")
        self.workspace_members = FakeCollection("workspace_members")
        self.projects = FakeCollection("projects")
        self.api_keys = FakeCollection("api_keys")
        self.execution_reports = FakeCollection("execution_reports")
        self.audit_log = FakeCollection("audit_log")
        self.policies = FakeCollection("policies")
        self.logs = FakeCollection("logs")
        self.policies = FakeCollection("policies")
        self.approvals = FakeCollection("approvals")
        self.email_tokens = FakeCollection("email_tokens")
        self.sso_configs = FakeCollection("sso_configs")
        self.idempotency_records = FakeCollection("idempotency_records")
        self.effect_ledger = FakeCollection("effect_ledger")
        self.leader_locks = FakeCollection("leader_locks")


@pytest.fixture()
def fake_db(monkeypatch):
    from app import database, main
    from app.config import settings
    from app.routers import websocket as ws_router
    from app.services.redis_service import reset_in_memory_auth_state

    reset_in_memory_auth_state()
    db = FakeDatabase()
    ws_router.workspace_manager.active_connections.clear()
    ws_router.manager.active_connections.clear()

    # Keep unit tests isolated from production cookie/env flags in backend/.env.
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    monkeypatch.setattr(settings, "COOKIE_SECURE", False)
    monkeypatch.setattr(settings, "COOKIE_SAMESITE", "lax")

    database.db_helper.db = db
    monkeypatch.setattr(database, "get_database", lambda: db)
    monkeypatch.setattr(main, "connect_to_mongo", lambda: None)
    monkeypatch.setattr(main, "close_mongo_connection", lambda: None)
    monkeypatch.setattr(main, "get_database", lambda: db)
    yield db
    reset_in_memory_auth_state()
    ws_router.workspace_manager.active_connections.clear()
    ws_router.manager.active_connections.clear()
