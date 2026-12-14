"""SQL queries grouped by the table they own."""

from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager

import asyncpg

from ..models import Post
from .models import Delivery
from .communities import Communities
from .schema import initialize


class PostsRepository:
    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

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


class PositionsRepository:
    """Newest message seen per reader and source, used as a scan checkpoint."""

    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

    async def get(self, reader: str, peer_id: int) -> int:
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


class RecipientsRepository:
    """Chat IDs of allowlisted recipients that sent /start to the bot."""

    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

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


class DeliveriesRepository:
    """Per-recipient delivery queue."""

    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

    @asynccontextmanager
    async def claim(self, username: str) -> AsyncIterator[tuple[asyncpg.Connection, Delivery | None]]:
        async with self.pool.acquire() as connection, connection.transaction():
            row = await connection.fetchrow(
                """SELECT posts.*, next_part
                   FROM report_deliveries AS delivery JOIN posts USING (peer_id, message_id)
                   WHERE username = $1 AND delivered_at IS NULL
                   ORDER BY published_at, peer_id, message_id
                   LIMIT 1 FOR UPDATE OF delivery SKIP LOCKED""",
                username,
            )
            yield connection, Delivery.from_row(row) if row is not None else None

    async def mark_delivered(
        self, connection: asyncpg.Connection, username: str, delivery: Delivery, complete: bool,
    ) -> None:
        await connection.execute(
            """UPDATE report_deliveries SET next_part = next_part + 1,
                   delivered_at = CASE WHEN $4 THEN now() END
               WHERE username = $1 AND peer_id = $2 AND message_id = $3""",
            username, delivery.post.peer_id, delivery.post.message_id, complete,
        )


class Database:
    """Facade over the repositories used by the service."""

    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool
        self.posts = PostsRepository(pool)
        self.communities = Communities(pool)
        self.positions = PositionsRepository(pool)
        self.recipients = RecipientsRepository(pool)
        self.deliveries = DeliveriesRepository(pool)

    async def initialize(self) -> None:
        await initialize(self.pool)

    async def position(self, reader: str, peer_id: int) -> int:
        return await self.positions.get(reader, peer_id)

    async def advance(self, reader: str, peer_id: int, newest_id: int) -> None:
        await self.positions.advance(reader, peer_id, newest_id)

    async def save(self, post: Post, recipients: tuple[str, ...]) -> None:
        await self.posts.save(post, recipients)

    async def register(self, username: str, chat_id: int) -> None:
        await self.recipients.register(username, chat_id)

    async def chat_id(self, username: str) -> int | None:
        return await self.recipients.chat_id(username)

    def claim(
        self, username: str,
    ) -> AbstractAsyncContextManager[tuple[asyncpg.Connection, Delivery | None]]:
        return self.deliveries.claim(username)

    async def delivered(
        self, connection: asyncpg.Connection, username: str, delivery: Delivery, complete: bool,
    ) -> None:
        await self.deliveries.mark_delivered(connection, username, delivery, complete)
