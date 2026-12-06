"""Pytest fixtures and faithful async in-memory Motor double for backend approval tests."""

from __future__ import annotations

import asyncio
import copy
from datetime import datetime, timezone
import os
import re
import sys
from pathlib import Path
from typing import Any, Optional

import pytest
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

os.environ.setdefault("JWT_SECRET", "test-jwt-secret-key-for-backend-tests-only")
os.environ.setdefault("MONGODB_URL", "mongodb://localhost:27017")
os.environ.setdefault("DATABASE_NAME", "aegis_cloud_test")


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

    async def update_one(self, query: dict[str, Any], update: dict[str, Any]) -> _FakeUpdateResult:
        async with self._lock:
            for d in self._docs:
                if _matches(d, query):
                    for k, v in update.get("$set", {}).items():
                        d[k] = copy.deepcopy(v)
                    return _FakeUpdateResult(1, 1)
            return _FakeUpdateResult(0, 0)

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
        self.approvals = FakeCollection("approvals")


@pytest.fixture()
def fake_db(monkeypatch):
    from app import database, main
    from app.routers import websocket as ws_router

    db = FakeDatabase()
    ws_router.workspace_manager.active_connections.clear()
    ws_router.manager.active_connections.clear()

    database.db_helper.db = db
    monkeypatch.setattr(database, "get_database", lambda: db)
    monkeypatch.setattr(main, "connect_to_mongo", lambda: None)
    monkeypatch.setattr(main, "close_mongo_connection", lambda: None)
    monkeypatch.setattr(main, "get_database", lambda: db)
    yield db
    ws_router.workspace_manager.active_connections.clear()
    ws_router.manager.active_connections.clear()
