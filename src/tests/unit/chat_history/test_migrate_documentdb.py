# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from comps.chat_history.utils import migrate_documentdb as m

# One document as documentdb_core.bson_to_json_string returns it (canonical extended JSON).
SOURCE_DOC = json.dumps({
    "_id": {"$oid": "507f1f77bcf86cd799439011"},
    "history": [{
        "question": "What is AI?",
        "answer": "Artificial intelligence.",
        "metadata": {"reranked_docs": [{"score": {"$numberDouble": "0.875"}, "page": {"$numberInt": "3"},
                                        "size": {"$numberLong": "12345678901"},
                                        "seen": {"$date": {"$numberLong": "1767225600000"}}}],
                     "nan": {"$numberDouble": "NaN"}},
    }],
    "user_id": "user-a",
    "history_name": "What is AI?",
    "created_at": {"$date": {"$numberLong": "1767225600123"}},
})


def test_to_row_converts_canonical_extended_json():
    history_id, user_id, name, created_at, history = m.to_row(SOURCE_DOC)
    assert (history_id, user_id, name) == ("507f1f77bcf86cd799439011", "user-a", "What is AI?")
    assert created_at == datetime(2026, 1, 1, 0, 0, 0, 123000, tzinfo=timezone.utc)
    meta = json.loads(history)[0]["metadata"]
    assert meta["reranked_docs"][0] == {"score": 0.875, "page": 3, "size": 12345678901,
                                        "seen": "2026-01-01T00:00:00+00:00"}
    assert meta["nan"] is None


def test_to_row_accepts_missing_created_at_and_relaxed_dates():
    doc = json.loads(SOURCE_DOC)
    del doc["created_at"]
    assert m.to_row(json.dumps(doc))[3] is None
    doc["created_at"] = {"$date": "2026-01-01T00:00:00.5Z"}
    assert m.to_row(json.dumps(doc))[3] == datetime(2026, 1, 1, 0, 0, 0, 500000, tzinfo=timezone.utc)


def test_plain_keeps_ordinary_objects_with_dollar_free_keys():
    assert m.plain({"a": [1, {"b": "c"}], "d": None}) == {"a": [1, {"b": "c"}], "d": None}


def test_to_row_rejects_a_document_without_owner():
    doc = json.loads(SOURCE_DOC)
    del doc["user_id"]
    with pytest.raises(m.MigrationError, match="has no field 'user_id'"):
        m.to_row(json.dumps(doc))


class _Cursor:
    def __init__(self, docs):
        self.docs = list(docs)

    async def fetch(self, n):
        batch, self.docs = self.docs[:n], self.docs[n:]
        return [(d,) for d in batch]


@asynccontextmanager
async def _no_transaction():
    yield


def _source(docs=(), error=None):
    conn = MagicMock()
    conn.transaction = _no_transaction
    conn.cursor = AsyncMock(side_effect=error, return_value=_Cursor(docs))
    return conn


def _target(present):
    """A target already holding `present` (id -> (owner, name)); writes follow COPY_SQL."""
    table = dict(present)
    conn = MagicMock()
    conn.transaction = _no_transaction
    conn.execute = AsyncMock()

    async def executemany(sql, rows):
        for history_id, user_id, name, *_ in rows:
            if history_id not in table or table[history_id][0] == user_id:
                table[history_id] = (user_id, name)

    conn.executemany = AsyncMock(side_effect=executemany)
    conn.fetch = AsyncMock(side_effect=lambda sql, ids: [(i, table[i][0]) for i in ids if i in table])
    return conn, table


def _doc(history_id, user="user-a"):
    return json.dumps({"_id": {"$oid": history_id}, "user_id": user, "history_name": "n", "history": []})


@pytest.mark.asyncio
async def test_copy_updates_earlier_copies_and_keeps_rows_only_in_the_table(monkeypatch):
    monkeypatch.setattr(m, "BATCH_SIZE", 2)
    ids = [f"{i:024x}" for i in range(5)]
    target, table = _target(present={ids[0]: ("user-a", "old name"), "f" * 24: ("user-b", "written later")})
    assert await m.copy_histories(_source([_doc(i) for i in ids]), target) == 5
    assert table == {**{i: ("user-a", "n") for i in ids}, "f" * 24: ("user-b", "written later")}
    assert target.executemany.await_count == 3
    assert "ON CONFLICT (id) DO UPDATE" in target.executemany.await_args.args[0]


@pytest.mark.asyncio
async def test_copy_fails_when_an_id_belongs_to_another_user_and_rolls_the_copy_back():
    target, _ = _target(present={"a" * 24: ("user-b", "n")})
    rolled_back = []

    @asynccontextmanager
    async def transaction():
        try:
            yield
        except m.MigrationError:
            rolled_back.append(True)
            raise

    target.transaction = transaction
    with pytest.raises(m.MigrationError, match="owned by another user"):
        await m.copy_histories(_source([_doc("a" * 24)]), target)
    assert rolled_back == [True]


@pytest.mark.asyncio
async def test_copy_reports_an_unreadable_store():
    target, _ = _target(present={})
    with pytest.raises(m.MigrationError, match="cannot read the earlier chat history store: relation missing"):
        await m.copy_histories(_source(error=RuntimeError("relation missing")), target)


@pytest.fixture
def migration_env(monkeypatch):
    for prefix, db in (("SOURCE_POSTGRES", "SOURCE_DATABASE_NAME"), ("CHAT_HISTORY_POSTGRES", "CHAT_HISTORY_DATABASE_NAME")):
        for suffix in ("HOST", "USER", "PASSWORD"):
            monkeypatch.setenv(f"{prefix}_{suffix}", "h")
        monkeypatch.setenv(db, "x")


@pytest.mark.asyncio
async def test_migrate_reports_an_unreachable_store(migration_env):
    with patch.object(m.asyncpg, "connect", AsyncMock(side_effect=OSError("connection refused"))):
        with pytest.raises(m.MigrationError, match="cannot connect to the earlier chat history store at h: connection refused"):
            await m.migrate()


def test_to_row_drops_nul_characters_and_non_finite_numbers():
    doc = json.dumps({"_id": {"$oid": "a" * 24}, "user_id": "u", "history_name": "pdf\u0000 title",
                      "history": [{"question": "q\u0000", "answer": "a",
                                   "metadata": {"x": {"$numberDouble": "Infinity"}, "k\u0000": 1}}]})
    _, _, name, _, history = m.to_row(doc)
    assert name == "pdf title"
    assert json.loads(history) == [{"question": "q", "answer": "a", "metadata": {"x": None, "k": 1}}]


def test_main_fails_on_missing_environment(monkeypatch, capsys):
    for var in ("SOURCE_POSTGRES_HOST", "SOURCE_POSTGRES_USER", "SOURCE_POSTGRES_PASSWORD", "SOURCE_DATABASE_NAME"):
        monkeypatch.delenv(var, raising=False)
    assert m.main() == 1
    assert "missing environment: SOURCE_POSTGRES_HOST" in capsys.readouterr().err


def test_main_prints_counts(migration_env, monkeypatch, capsys):
    conn = MagicMock()
    conn.close = AsyncMock()
    monkeypatch.setattr(m.asyncpg, "connect", AsyncMock(return_value=conn))
    monkeypatch.setattr(m, "copy_histories", AsyncMock(return_value=3))
    assert m.main() == 0
    assert "chat history migration: copied=3" in capsys.readouterr().out


def test_to_row_rejects_a_name_that_is_not_text():
    doc = json.dumps({"_id": {"$oid": "a" * 24}, "user_id": "u", "history_name": {"$numberInt": "7"}, "history": []})
    with pytest.raises(m.MigrationError, match="unexpected shape"):
        m.to_row(doc)


@pytest.mark.asyncio
async def test_migrate_reports_a_failed_write(migration_env, monkeypatch):
    conn = MagicMock()
    conn.close = AsyncMock()
    monkeypatch.setattr(m.asyncpg, "connect", AsyncMock(return_value=conn))
    monkeypatch.setattr(m, "copy_histories", AsyncMock(side_effect=m.asyncpg.InsufficientPrivilegeError("permission denied for table chat_histories")))
    with pytest.raises(m.MigrationError, match="database error during the move: permission denied"):
        await m.migrate()
    assert conn.close.await_count == 2


def test_plain_keeps_decimals_as_written():
    assert m.plain({"$numberDecimal": "0.1000000000000000055511151231257827"}) == "0.1000000000000000055511151231257827"


def test_to_row_names_the_document_with_a_malformed_date():
    doc = json.dumps({"_id": {"$oid": "a" * 24}, "user_id": "u", "history_name": "n", "created_at": {}, "history": []})
    with pytest.raises(m.MigrationError, match=r"document \{'\$oid': 'aaaaaaaaaaaaaaaaaaaaaaaa'\} has no field '\$date'"):
        m.to_row(doc)


def test_to_row_names_the_document_with_an_unreadable_date():
    doc = json.dumps({"_id": "h1", "user_id": "u", "history_name": "n", "created_at": "yesterday", "history": []})
    with pytest.raises(m.MigrationError, match="document 'h1' has a value that cannot be read: Invalid isoformat"):
        m.to_row(doc)


def test_to_row_reports_a_document_that_is_not_json():
    with pytest.raises(m.MigrationError, match="a document is not valid JSON"):
        m.to_row("{not json")
