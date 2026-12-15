# Copyright (C) 2024-2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
import math
import secrets
from datetime import datetime, timezone
from typing import Any, List, Optional

import asyncpg

from comps.cores.mega.logger import get_erag_logger
from comps.cores.proto.docarray import ChatMessage, ChatHistoryName


logger = get_erag_logger(f"{__file__.split('comps/')[1].split('/', 1)[0]}_microservice")

TABLE = "chat_histories"

# Serialised so that two replicas starting at once do not race on CREATE TABLE.
SCHEMA_LOCK_KEY = 4210
SCHEMA_DDL = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
    id           text PRIMARY KEY,
    user_id      text NOT NULL,
    history_name text NOT NULL,
    created_at   timestamptz,
    history      jsonb NOT NULL DEFAULT '[]'::jsonb
);
CREATE INDEX IF NOT EXISTS {TABLE}_user_id_idx ON {TABLE} (user_id, created_at);
"""

STATEMENT_TIMEOUT_SECONDS = 30.0

INSERT_SQL = (
    f"INSERT INTO {TABLE} (id, user_id, history_name, created_at, history) "
    "VALUES ($1, $2, $3, $4, $5::jsonb)"
)


async def ensure_schema(conn) -> None:
    """Creates the table and index; call inside a transaction, which holds the lock until it ends."""
    await conn.execute("SELECT pg_advisory_xact_lock($1)", SCHEMA_LOCK_KEY)
    await conn.execute(SCHEMA_DDL)


def generate_history_title(history: List[ChatMessage]) -> str:
	return history[0].question[:30] if len(history[0].question) > 30 else history[0].question


def new_history_id() -> str:
    """Returns a random id in the 24-hex shape of the ids already held by clients."""
    return secrets.token_hex(12)


def to_milliseconds(created_at: datetime) -> datetime:
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    return created_at.replace(microsecond=(created_at.microsecond // 1000) * 1000)


def _format_created_at(created_at: Optional[datetime]) -> Optional[str]:
    if not created_at:
        return None
    return to_milliseconds(created_at).isoformat()


def jsonb_safe(value: Any) -> Any:
    """Drops what PostgreSQL text and JSONB cannot hold: NUL characters and non-finite numbers."""
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, list):
        return [jsonb_safe(v) for v in value]
    if isinstance(value, dict):
        return {jsonb_safe(k): jsonb_safe(v) for k, v in value.items()}
    return value


def messages_json(messages: list) -> str:
    return json.dumps(jsonb_safe(messages), allow_nan=False)


def history_document(row: Any) -> dict:
    created_at = row["created_at"]
    if created_at is not None:
        created_at = created_at.astimezone(timezone.utc).replace(tzinfo=None)
    return {
        "_id": row["id"],
        "history": json.loads(row["history"]),
        "user_id": row["user_id"],
        "history_name": row["history_name"],
        "created_at": created_at,
    }


class EragChatHistoryConnector:
    def __init__(self, host, port, user, password, db_name) -> None:
        self.host = host
        self.port = int(port)
        self.user = user
        self.password = password
        self.db_name = db_name
        self.pool: Optional[asyncpg.Pool] = None

    async def init_async(self) -> None:
        self.pool = await asyncpg.create_pool(
            host=self.host,
            port=self.port,
            user=self.user,
            password=self.password,
            database=self.db_name,
            min_size=1,
            max_size=8,
            command_timeout=STATEMENT_TIMEOUT_SECONDS,
        )
        try:
            async with self.pool.acquire() as conn:
                async with conn.transaction():
                    await ensure_schema(conn)
        except Exception:
            await self.close()
            raise
        logger.info("Connected to the chat history database.")

    async def close(self) -> None:
        if self.pool is not None:
            await self.pool.close()
            self.pool = None
            logger.info("Connection to database cluster closed.")

    async def _fetch_owned(self, conn, sql: str, history_id: str, user_id: str, *args) -> Any:
        """Runs a statement limited to the user's own row; when nothing matched, raises the reason."""
        row = await conn.fetchrow(sql, history_id, user_id, *args)
        if row is None:
            owner = await conn.fetchval(f"SELECT user_id FROM {TABLE} WHERE id = $1", history_id)
            if owner is not None and owner != user_id:
                raise ValueError(f"User ID {user_id} does not match the history's user ID {owner}.")
            raise ValueError(f"Chat history with id {history_id} not found.")
        return row

    async def create_new_history(self, chat_history: List[ChatMessage], user_id: str) -> ChatHistoryName:
        """
        Inserts a new chat history into the database.
        """
        try:
            history_id = new_history_id()
            history_name = jsonb_safe(generate_history_title(chat_history))
            created_at = to_milliseconds(datetime.now(timezone.utc))
            async with self.pool.acquire() as conn:
                await conn.execute(
                    INSERT_SQL, history_id, user_id, history_name, created_at, messages_json([m.model_dump() for m in chat_history]))
        except Exception as e:
            err_msg = f"Error inserting history: {chat_history[0].question} for user_id: {user_id}: {e}"
            logger.error(err_msg)
            raise Exception(err_msg) from e
        logger.info(f"History inserted: {history_id}")
        return ChatHistoryName(id=history_id, history_name=history_name, created_at=_format_created_at(created_at))

    async def append_history(self, history_id: str, chat_history: List[ChatMessage], user_id: str) -> ChatHistoryName:
        """
        Updates an existing chat history in the database.
        """
        try:
            async with self.pool.acquire() as conn:
                row = await self._fetch_owned(
                    conn,
                    f"UPDATE {TABLE} SET history = history || $3::jsonb "
                    "WHERE id = $1 AND user_id = $2 RETURNING history_name, created_at",
                    history_id, user_id, messages_json([m.model_dump() for m in chat_history]))
        except ValueError as e:
            err_msg = f"Error updating history with id: {history_id}: {e}"
            logger.error(err_msg)
            raise ValueError(err_msg) from e
        except Exception as e:
            err_msg = f"Error updating history with id: {history_id}: {e}"
            logger.error(err_msg)
            raise Exception(err_msg) from e
        logger.info(f"History with id: {history_id} updated")
        return ChatHistoryName(id=history_id, history_name=row["history_name"],
                               created_at=_format_created_at(row["created_at"]))

    async def change_history_name(self, history_id: str, history_name: str, user_id: str) -> None:
        """
        Changes the name of an existing chat history in the database.
        """
        try:
            history_name = jsonb_safe(history_name)
            if history_name is None or history_name.strip() == "":
                raise ValueError("History name cannot be empty.")

            if len(history_name) > 250:
                raise ValueError("History name cannot be longer than 250 characters.")

            async with self.pool.acquire() as conn:
                await self._fetch_owned(
                    conn, f"UPDATE {TABLE} SET history_name = $3 WHERE id = $1 AND user_id = $2 RETURNING id",
                    history_id, user_id, history_name)
        except ValueError as e:
            err_msg = f"Error changing history name with id: {history_id}: {e}"
            logger.error(err_msg)
            raise ValueError(err_msg) from e
        except Exception as e:
            err_msg = f"Error changing history name with id: {history_id}: {e}"
            logger.error(err_msg)
            raise Exception(err_msg) from e
        logger.info(f"History name with id: {history_id} changed to {history_name}")

    async def delete_history(self, history_id: str, user_id: str) -> None:
        """
        Deletes a history from the database.
        """
        try:
            async with self.pool.acquire() as conn:
                await self._fetch_owned(
                    conn, f"DELETE FROM {TABLE} WHERE id = $1 AND user_id = $2 RETURNING id", history_id, user_id)
        except Exception as e:
            err_name = f"Error deleting history with id: {history_id}: {e}"
            logger.error(err_name)
            raise Exception(err_name) from e
        logger.info(f"History with id: {history_id} deleted")

    async def get_all_histories_for_user(self, user_id: str) -> list[ChatHistoryName]:
        """
        Retrieves all histories for specific user from the database.
        """
        try:
            async with self.pool.acquire() as conn:
                rows = await conn.fetch(
                    f"SELECT id, history_name, created_at FROM {TABLE} "
                    "WHERE user_id = $1 ORDER BY created_at NULLS FIRST, id", user_id)
            parsed_histories = [
                ChatHistoryName(id=r["id"], history_name=r["history_name"],
                                created_at=_format_created_at(r["created_at"]))
                for r in rows
            ]
        except ValueError as e:
            err_msg = f"Error retrieving histories for user: {user_id}: {e}"
            logger.error(err_msg)
            raise ValueError(err_msg) from e
        except Exception as e:
            err_name = f"Error retrieving histories for user: {user_id}: {e}"
            logger.error(err_name)
            raise Exception(err_name) from e
        return parsed_histories

    async def get_history_by_id(self, history_id: str, user_id: str) -> dict:
        """
        Retrieves history from the database by its id.
        """
        try:
            async with self.pool.acquire() as conn:
                row = await self._fetch_owned(
                    conn,
                    f"SELECT id, user_id, history_name, created_at, history FROM {TABLE} "
                    "WHERE id = $1 AND user_id = $2",
                    history_id, user_id)
        except ValueError as e:
            err_msg = f"Error retrieving history for user: {user_id} with id: {history_id}: {e}"
            logger.error(err_msg)
            raise ValueError(err_msg) from e
        except Exception as e:
            err_name = f"Error retrieving history for user: {user_id} with id: {history_id}: {e}"
            logger.error(err_name)
            raise Exception(err_name) from e
        return history_document(row)
