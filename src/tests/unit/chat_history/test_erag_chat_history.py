# Copyright (C) 2024-2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from comps.cores.proto.docarray import ChatMessage
from comps.chat_history.utils.erag_chat_history import EragChatHistoryConnector, history_document, jsonb_safe

HID = "507f1f77bcf86cd799439011"
USER = "test-user-123"
CREATED = datetime(2026, 1, 15, 12, 0, 0, 123000, tzinfo=timezone.utc)  # stored at millisecond precision


@pytest.fixture
def conn():
    c = MagicMock()
    c.fetchval = AsyncMock(return_value=USER)
    c.fetchrow = AsyncMock(return_value={"history_name": "Test Chat Session", "created_at": CREATED})
    c.fetch = AsyncMock(return_value=[])
    c.execute = AsyncMock()
    return c


def _pool_with(conn):
    pool = MagicMock()

    @asynccontextmanager
    async def acquire():
        yield conn

    @asynccontextmanager
    async def transaction():
        yield

    conn.transaction = transaction
    pool.acquire = acquire
    pool.close = AsyncMock()
    return pool


@pytest.fixture
def test_class(conn):
    connector = EragChatHistoryConnector("localhost", 5432, "chat_history", "secret", "chat_history")
    connector.pool = _pool_with(conn)
    return connector


@pytest.fixture
def mock_chat_history():
    return [
        ChatMessage(question="What is AI?", answer="AI is artificial intelligence."),
        ChatMessage(question="How does ML work?", answer="ML uses algorithms to learn patterns.")
    ]


def test_erag_chat_history_connector_initialization_succeeds():
    connector = EragChatHistoryConnector("localhost", "5432", "u", "p", "db")
    assert connector.port == 5432 and connector.pool is None


@pytest.mark.asyncio
async def test_init_async_creates_the_schema_under_a_lock(monkeypatch, conn):
    pool = _pool_with(conn)
    create_pool = AsyncMock(return_value=pool)
    monkeypatch.setattr("comps.chat_history.utils.erag_chat_history.asyncpg.create_pool", create_pool)
    connector = EragChatHistoryConnector("localhost", 5432, "u", "p", "db")

    await connector.init_async()

    assert create_pool.await_count == 1
    statements = [c.args[0] for c in conn.execute.await_args_list]
    assert statements[0].startswith("SELECT pg_advisory_xact_lock") and "CREATE TABLE" in statements[1]
    assert connector.pool is pool


@pytest.mark.asyncio
async def test_init_async_closes_the_pool_when_the_schema_fails(monkeypatch, conn):
    conn.execute = AsyncMock(side_effect=[None, RuntimeError("permission denied")])
    pool = _pool_with(conn)
    monkeypatch.setattr("comps.chat_history.utils.erag_chat_history.asyncpg.create_pool",
                        AsyncMock(return_value=pool))
    connector = EragChatHistoryConnector("localhost", 5432, "u", "p", "db")

    with pytest.raises(RuntimeError, match="permission denied"):
        await connector.init_async()

    pool.close.assert_awaited_once()
    assert connector.pool is None


@pytest.mark.asyncio
async def test_create_new_history_succeeds(test_class, conn, mock_chat_history):
    result = await test_class.create_new_history(mock_chat_history, USER)
    args = conn.execute.await_args.args
    assert "INSERT INTO chat_histories" in args[0]
    history_id, user_id, history_name, created_at, history = args[1:]
    assert result.id == history_id and len(history_id) == 24 and int(history_id, 16) >= 0
    assert user_id == USER
    assert history_name == result.history_name == "What is AI?"
    assert created_at.microsecond % 1000 == 0
    assert [m["question"] for m in json.loads(history)] == ["What is AI?", "How does ML work?"]
    assert result.created_at.endswith("+00:00")


@pytest.mark.asyncio
async def test_create_new_history_truncates_long_title(test_class):
    q = "x" * 40
    result = await test_class.create_new_history([ChatMessage(question=q, answer="a")], USER)
    assert result.history_name == "x" * 30


@pytest.mark.asyncio
async def test_create_new_history_raises_exception_on_insert_failure(test_class, conn, mock_chat_history):
    conn.execute.side_effect = Exception("Database error")
    with pytest.raises(Exception, match="Error inserting history: What is AI\\? for user_id: test-user-123: Database error"):
        await test_class.create_new_history(mock_chat_history, USER)


@pytest.mark.asyncio
async def test_append_history_appends_in_one_statement(test_class, conn, mock_chat_history):
    result = await test_class.append_history(HID, mock_chat_history, USER)
    sql, *params = conn.fetchrow.await_args.args
    assert "history = history || $3::jsonb" in sql and "user_id = $2" in sql
    assert params[:2] == [HID, USER]
    assert result.id == HID and result.history_name == "Test Chat Session"
    assert result.created_at == "2026-01-15T12:00:00.123000+00:00"


@pytest.mark.asyncio
async def test_append_history_raises_exception_when_history_not_found(test_class, conn, mock_chat_history):
    conn.fetchrow.return_value = None
    conn.fetchval.return_value = None
    with pytest.raises(ValueError, match=f"Error updating history with id: {HID}: Chat history with id {HID} not found."):
        await test_class.append_history(HID, mock_chat_history, USER)


@pytest.mark.asyncio
async def test_append_history_reports_a_row_deleted_meanwhile_as_not_found(test_class, conn, mock_chat_history):
    conn.fetchrow.return_value = None
    with pytest.raises(ValueError, match=f"Chat history with id {HID} not found."):
        await test_class.append_history(HID, mock_chat_history, USER)


@pytest.mark.asyncio
async def test_append_history_raises_exception_when_user_id_mismatch(test_class, conn, mock_chat_history):
    conn.fetchrow.return_value = None
    with pytest.raises(ValueError, match="User ID other-user does not match the history's user ID test-user-123."):
        await test_class.append_history(HID, mock_chat_history, "other-user")


@pytest.mark.asyncio
async def test_append_history_raises_exception_on_save_failure(test_class, conn, mock_chat_history):
    conn.fetchrow.side_effect = Exception("Save failed")
    with pytest.raises(Exception, match=f"Error updating history with id: {HID}: Save failed"):
        await test_class.append_history(HID, mock_chat_history, USER)


@pytest.mark.asyncio
async def test_change_history_name_succeeds(test_class, conn):
    await test_class.change_history_name(HID, "New Name", USER)
    sql, *params = conn.fetchrow.await_args.args
    assert "SET history_name = $3" in sql and "user_id = $2" in sql and params == [HID, USER, "New Name"]
    conn.fetchval.assert_not_awaited()


@pytest.mark.parametrize("history_name, expected_message", [
    (None, f"Error changing history name with id: {HID}: History name cannot be empty."),
    ("", f"Error changing history name with id: {HID}: History name cannot be empty."),
    ("   ", f"Error changing history name with id: {HID}: History name cannot be empty."),
    ("n" * 251, f"Error changing history name with id: {HID}: History name cannot be longer than 250 characters."),
])
@pytest.mark.asyncio
async def test_change_history_name_rejects_bad_names(test_class, conn, history_name, expected_message):
    with pytest.raises(ValueError, match=expected_message):
        await test_class.change_history_name(HID, history_name, USER)
    conn.fetchrow.assert_not_awaited()


@pytest.mark.asyncio
async def test_change_history_name_raises_exception_when_history_not_found(test_class, conn):
    conn.fetchrow.return_value = None
    conn.fetchval.return_value = None
    with pytest.raises(ValueError, match=f"Chat history with id {HID} not found."):
        await test_class.change_history_name(HID, "New Name", USER)


@pytest.mark.asyncio
async def test_change_history_name_raises_exception_when_user_id_mismatch(test_class, conn):
    conn.fetchrow.return_value = None
    with pytest.raises(ValueError, match="User ID other-user does not match"):
        await test_class.change_history_name(HID, "New Name", "other-user")


@pytest.mark.asyncio
async def test_delete_history_succeeds(test_class, conn):
    await test_class.delete_history(HID, USER)
    sql, *params = conn.fetchrow.await_args.args
    assert sql.startswith("DELETE FROM chat_histories") and "user_id = $2" in sql and params == [HID, USER]
    conn.fetchval.assert_not_awaited()


@pytest.mark.asyncio
async def test_delete_history_raises_exception_when_history_not_found(test_class, conn):
    conn.fetchrow.return_value = None
    conn.fetchval.return_value = None
    with pytest.raises(Exception, match=f"Error deleting history with id: {HID}: Chat history with id {HID} not found."):
        await test_class.delete_history(HID, USER)


@pytest.mark.asyncio
async def test_delete_history_raises_exception_when_user_id_mismatch(test_class, conn):
    conn.fetchrow.return_value = None
    with pytest.raises(Exception, match="User ID other-user does not match"):
        await test_class.delete_history(HID, "other-user")


@pytest.mark.asyncio
async def test_get_all_histories_for_user_succeeds(test_class, conn):
    conn.fetch.return_value = [
        {"id": HID, "history_name": "First", "created_at": CREATED},
        {"id": "507f1f77bcf86cd799439012", "history_name": "Old", "created_at": None},
    ]
    result = await test_class.get_all_histories_for_user(USER)
    sql, user_id = conn.fetch.await_args.args
    assert "WHERE user_id = $1" in sql and user_id == USER
    assert "ORDER BY created_at NULLS FIRST, id" in sql
    assert [(r.id, r.history_name) for r in result] == [(HID, "First"), ("507f1f77bcf86cd799439012", "Old")]
    assert result[0].created_at == "2026-01-15T12:00:00.123000+00:00"
    assert result[1].created_at is None


@pytest.mark.asyncio
async def test_get_all_histories_for_user_raises_exception_on_find_failure(test_class, conn):
    conn.fetch.side_effect = Exception("Database connection error")
    with pytest.raises(Exception, match="Error retrieving histories for user: test-user-123: Database connection error"):
        await test_class.get_all_histories_for_user(USER)


def _row(user_id=USER, created_at=CREATED):
    return {"id": HID, "user_id": user_id, "history_name": "Test Chat Session", "created_at": created_at,
            "history": json.dumps([{"question": "q", "answer": "a", "metadata": {"reranked_docs": [{"score": 0.5}]}}])}


@pytest.mark.asyncio
async def test_get_history_by_id_keeps_the_document_shape(test_class, conn):
    conn.fetchrow.return_value = _row()
    result = await test_class.get_history_by_id(HID, USER)
    assert "WHERE id = $1 AND user_id = $2" in conn.fetchrow.await_args.args[0]
    assert result == {
        "_id": HID,
        "history": [{"question": "q", "answer": "a", "metadata": {"reranked_docs": [{"score": 0.5}]}}],
        "user_id": USER,
        "history_name": "Test Chat Session",
        "created_at": datetime(2026, 1, 15, 12, 0, 0, 123000),
    }


@pytest.mark.asyncio
async def test_get_history_by_id_raises_exception_when_history_not_found(test_class, conn):
    conn.fetchrow.return_value = None
    with pytest.raises(ValueError, match=f"Chat history with id {HID} not found."):
        await test_class.get_history_by_id(HID, USER)


@pytest.mark.asyncio
async def test_get_history_by_id_raises_exception_when_user_id_mismatch(test_class, conn):
    conn.fetchrow.return_value = None
    conn.fetchval.return_value = "someone-else"
    with pytest.raises(ValueError, match="User ID test-user-123 does not match"):
        await test_class.get_history_by_id(HID, USER)


@pytest.mark.asyncio
async def test_get_history_by_id_raises_exception_on_get_failure(test_class, conn):
    conn.fetchrow.side_effect = Exception("Database error")
    with pytest.raises(Exception, match="Error retrieving history for user: test-user-123 with id: .*: Database error"):
        await test_class.get_history_by_id(HID, USER)


def test_history_document_converts_other_time_zones_to_naive_utc():
    row = _row(created_at=datetime(2026, 1, 15, 13, 0, 0, 999000, tzinfo=timezone(timedelta(hours=1))))
    assert history_document(row)["created_at"] == datetime(2026, 1, 15, 12, 0, 0, 999000)
    assert history_document(_row(created_at=None))["created_at"] is None


def test_format_created_at_truncates_microseconds_to_milliseconds():
    """Test that _format_created_at normalizes microsecond precision to milliseconds."""
    from comps.chat_history.utils.erag_chat_history import _format_created_at

    dt_with_microseconds = datetime(2026, 3, 4, 22, 32, 0, 766889, tzinfo=timezone.utc)
    # DB-retrieved datetime with millisecond precision
    dt_from_db = datetime(2026, 3, 4, 22, 32, 0, 766000, tzinfo=timezone.utc)

    formatted_in_memory = _format_created_at(dt_with_microseconds)
    formatted_from_db = _format_created_at(dt_from_db)

    assert formatted_in_memory == formatted_from_db, \
        f"Timestamps should match after normalization: {formatted_in_memory} != {formatted_from_db}"
    assert formatted_in_memory == "2026-03-04T22:32:00.766000+00:00"


def test_format_created_at_adds_utc_to_naive_datetime():
    """Test that _format_created_at adds UTC timezone to naive datetimes from DB."""
    from comps.chat_history.utils.erag_chat_history import _format_created_at

    naive_dt = datetime(2026, 3, 4, 12, 0, 0, 500000)
    result = _format_created_at(naive_dt)
    assert "+00:00" in result, f"Should contain UTC offset: {result}"


def test_format_created_at_returns_none_for_none():
    """Test that _format_created_at returns None for None input (upgrade compat)."""
    from comps.chat_history.utils.erag_chat_history import _format_created_at

    assert _format_created_at(None) is None


@pytest.mark.asyncio
async def test_create_new_history_drops_what_postgresql_cannot_store(test_class, conn):
    messages = [ChatMessage(question="pasted\x00 text", answer="a", metadata={"score": float("nan")})]
    result = await test_class.create_new_history(messages, USER)
    history_name, history = conn.execute.await_args.args[3], conn.execute.await_args.args[5]
    assert history_name == result.history_name == "pasted text"
    assert "NaN" not in history and json.loads(history)[0]["metadata"] == {"score": None}


def test_jsonb_safe_leaves_ordinary_values_alone():
    value = {"a": [1, 2.5, "x", None, True], "b": {"c": "d"}}
    assert jsonb_safe(value) == value


@pytest.mark.asyncio
async def test_change_history_name_rejects_a_name_of_nul_characters(test_class, conn):
    with pytest.raises(ValueError, match="History name cannot be empty."):
        await test_class.change_history_name(HID, "\x00\x00", USER)
    conn.fetchrow.assert_not_awaited()
