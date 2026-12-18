# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Moves the conversations of release 3.1 into the chat history table; see the README, "Upgrading from 3.1"."""

import asyncio
import json
import os
import sys
from datetime import datetime, timezone
from typing import Any, AsyncIterator

import asyncpg

from .erag_chat_history import INSERT_SQL, TABLE, ensure_schema, jsonb_safe, messages_json, to_milliseconds

SOURCE_DB = "CHAT_HISTORY"
SOURCE_COLLECTION = "chat_history_collection"
SOURCE_SQL = (
    "SELECT documentdb_core.bson_to_json_string(document)::text "
    f"FROM documentdb_api.collection('{SOURCE_DB}', '{SOURCE_COLLECTION}')"
)
BATCH_SIZE = 500


class MigrationError(Exception):
    pass


def _date(value: Any) -> datetime:
    """Decodes the value of an extended JSON {"$date": ...}."""
    if isinstance(value, dict) and "$numberLong" in value:
        return datetime.fromtimestamp(int(value["$numberLong"]) / 1000, tz=timezone.utc)
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000, tz=timezone.utc)
    if isinstance(value, str):
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    raise MigrationError(f"unsupported date value {value!r}")


def plain(value: Any) -> Any:
    """Converts canonical extended JSON into plain JSON values.

    Dates nested in metadata become ISO strings, since JSON has no date type. What PostgreSQL cannot hold
    (non-finite numbers, NUL characters) is dropped later by jsonb_safe.
    """
    if isinstance(value, list):
        return [plain(v) for v in value]
    if not isinstance(value, dict):
        return value
    if len(value) == 1:
        (key, inner), = value.items()
        if key == "$oid":
            return inner
        if key == "$date":
            return _date(inner).isoformat()
        if key in ("$numberInt", "$numberLong"):
            return int(inner)
        if key == "$numberDouble":
            return float(inner)
        if key == "$numberDecimal":
            return inner  # a float would lose digits; JSON keeps the decimal as written
    return {k: plain(v) for k, v in value.items()}


def to_row(document_json: str) -> tuple:
    try:
        doc = json.loads(document_json)
    except json.JSONDecodeError as e:
        raise MigrationError(f"a document is not valid JSON: {e}") from e
    try:
        history_id = plain(doc["_id"])
        user_id = doc["user_id"]
        history_name = jsonb_safe(doc["history_name"])
        history = plain(doc.get("history") or [])
        created_at = doc.get("created_at")
        if created_at is not None:
            created_at = to_milliseconds(_date(created_at["$date"] if isinstance(created_at, dict) else created_at))
    except KeyError as e:
        raise MigrationError(f"document {doc.get('_id')!r} has no field {e}") from e
    except (ValueError, TypeError, OverflowError) as e:
        raise MigrationError(f"document {doc.get('_id')!r} has a value that cannot be read: {e}") from e
    if not all(isinstance(v, str) for v in (history_id, user_id, history_name)) or not isinstance(history, list):
        raise MigrationError(f"document {history_id!r} has an unexpected shape")
    return history_id, user_id, history_name, created_at, messages_json(history)


async def read_source(conn) -> AsyncIterator[list[tuple]]:
    try:
        async with conn.transaction():
            cursor = await conn.cursor(SOURCE_SQL)
            while records := await cursor.fetch(BATCH_SIZE):
                yield [to_row(r[0]) for r in records]
    except MigrationError:
        raise
    except Exception as e:
        raise MigrationError(f"cannot read the earlier chat history store: {e}") from e


COPY_SQL = INSERT_SQL + (
    " ON CONFLICT (id) DO UPDATE SET history_name = EXCLUDED.history_name, created_at = EXCLUDED.created_at,"
    f" history = EXCLUDED.history WHERE {TABLE}.user_id = EXCLUDED.user_id"
)


async def copy_histories(source, target) -> int:
    owners: dict[str, str] = {}
    async with target.transaction():
        await ensure_schema(target)
        async for rows in read_source(source):
            await target.executemany(COPY_SQL, rows)
            owners.update((r[0], r[1]) for r in rows)
        ids = list(owners)
        wrong = []
        for start in range(0, len(ids), BATCH_SIZE):
            batch = ids[start:start + BATCH_SIZE]
            present = dict(await target.fetch(f"SELECT id, user_id FROM {TABLE} WHERE id = ANY($1::text[])", batch))
            wrong += [i for i in batch if present.get(i) != owners[i]]
        if wrong:
            raise MigrationError(f"{len(wrong)} conversations missing or owned by another user after the move: {wrong[:10]}")
    return len(ids)


async def _connect(dsn: dict, role: str):
    try:
        return await asyncpg.connect(**dsn)
    except Exception as e:
        raise MigrationError(f"cannot connect to the {role} at {dsn['host']}: {e}") from e


def _dsn(prefix: str, database_var: str) -> dict:
    missing = [v for v in (f"{prefix}_HOST", f"{prefix}_USER", f"{prefix}_PASSWORD", database_var)
               if not os.getenv(v)]
    if missing:
        raise MigrationError(f"missing environment: {', '.join(missing)}")
    return {
        "host": os.environ[f"{prefix}_HOST"],
        "port": int(os.getenv(f"{prefix}_PORT", "5432")),
        "user": os.environ[f"{prefix}_USER"],
        "password": os.environ[f"{prefix}_PASSWORD"],
        "database": os.environ[database_var],
    }


async def migrate() -> None:
    source_dsn = _dsn("SOURCE_POSTGRES", "SOURCE_DATABASE_NAME")
    target_dsn = _dsn("CHAT_HISTORY_POSTGRES", "CHAT_HISTORY_DATABASE_NAME")
    source = await _connect(source_dsn, "earlier chat history store")
    target = None
    try:
        target = await _connect(target_dsn, "chat history database")
        total = await copy_histories(source, target)
    except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError) as e:
        raise MigrationError(f"database error during the move: {e}") from e
    finally:
        await source.close()
        if target is not None:
            await target.close()
    print(f"chat history migration: copied={total}", flush=True)


def main() -> int:
    try:
        asyncio.run(migrate())
    except MigrationError as e:
        print(f"chat history migration failed: {e}", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
