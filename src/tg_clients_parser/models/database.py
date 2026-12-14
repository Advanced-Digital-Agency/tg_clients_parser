from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import asyncpg

from . import Post

SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    peer_id BIGINT NOT NULL,
    message_id BIGINT NOT NULL,
    published_at TIMESTAMPTZ NOT NULL,
    client_name TEXT NOT NULL,
    task TEXT NOT NULL,
    source TEXT NOT NULL,
    PRIMARY KEY (peer_id, message_id)
);
CREATE TABLE IF NOT EXISTS scan_positions (
    reader TEXT NOT NULL,
    peer_id BIGINT NOT NULL,
    newest_id BIGINT NOT NULL,
    PRIMARY KEY (reader, peer_id)
);
CREATE TABLE IF NOT EXISTS report_recipients (
    username TEXT PRIMARY KEY,
    chat_id BIGINT NOT NULL
);
CREATE TABLE IF NOT EXISTS report_deliveries (
    username TEXT NOT NULL,
    peer_id BIGINT NOT NULL,
    message_id BIGINT NOT NULL,
    next_part INTEGER NOT NULL DEFAULT 0,
    delivered_at TIMESTAMPTZ,
    PRIMARY KEY (username, peer_id, message_id),
    FOREIGN KEY (peer_id, message_id) REFERENCES posts (peer_id, message_id)
);
CREATE INDEX IF NOT EXISTS pending_report_deliveries
    ON report_deliveries (username) WHERE delivered_at IS NULL;
"""


class Database:
    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

    async def initialize(self) -> None:
        async with self.pool.acquire() as connection, connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock(1856492025)")
            await connection.execute(SCHEMA)

    async def position(self, reader: str, peer_id: int) -> int:
        return await self.pool.fetchval(
            "SELECT newest_id FROM scan_positions WHERE reader = $1 AND peer_id = $2", reader, peer_id,
        ) or 0

    async def advance(self, reader: str, peer_id: int, newest_id: int) -> None:
        await self.pool.execute(
            """INSERT INTO scan_positions VALUES ($1, $2, $3)
               ON CONFLICT (reader, peer_id) DO UPDATE
               SET newest_id = GREATEST(scan_positions.newest_id, EXCLUDED.newest_id)""",
            reader, peer_id, newest_id,
        )

    async def save(self, post: Post, recipients: tuple[str, ...]) -> None:
        # Only the transaction that first discovers the post can queue it.
        await self.pool.execute(
            """WITH inserted AS (
                   INSERT INTO posts VALUES ($1, $2, $3, $4, $5, $6)
                   ON CONFLICT DO NOTHING
                   RETURNING peer_id, message_id
               )
               INSERT INTO report_deliveries (username, peer_id, message_id)
               SELECT username, peer_id, message_id
               FROM inserted CROSS JOIN unnest($7::text[]) AS username""",
            post.peer_id, post.message_id, post.published_at, post.client_name,
            post.task, post.source, recipients,
        )

    async def register(self, username: str, chat_id: int) -> None:
        await self.pool.execute(
            """INSERT INTO report_recipients VALUES ($1, $2)
               ON CONFLICT (username) DO UPDATE SET chat_id = EXCLUDED.chat_id""",
            username, chat_id,
        )

    async def chat_id(self, username: str) -> int | None:
        return await self.pool.fetchval(
            "SELECT chat_id FROM report_recipients WHERE username = $1", username,
        )

    @asynccontextmanager
    async def claim(self, username: str) -> AsyncIterator[tuple[asyncpg.Connection, asyncpg.Record | None]]:
        async with self.pool.acquire() as connection, connection.transaction():
            row = await connection.fetchrow(
                """SELECT posts.*, next_part
                   FROM report_deliveries AS delivery JOIN posts USING (peer_id, message_id)
                   WHERE username = $1 AND delivered_at IS NULL
                   ORDER BY published_at, peer_id, message_id
                   LIMIT 1 FOR UPDATE OF delivery SKIP LOCKED""",
                username,
            )
            yield connection, row

    async def delivered(
        self, connection: asyncpg.Connection, username: str, row: asyncpg.Record, complete: bool,
    ) -> None:
        await connection.execute(
            """UPDATE report_deliveries SET next_part = next_part + 1,
                   delivered_at = CASE WHEN $4 THEN now() END
               WHERE username = $1 AND peer_id = $2 AND message_id = $3""",
            username, row["peer_id"], row["message_id"], complete,
        )
