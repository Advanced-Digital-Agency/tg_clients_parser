"""PostgreSQL schema for posts, scan checkpoints and report deliveries."""

import asyncpg

SCHEMA = """
CREATE TABLE IF NOT EXISTS communities (
    source TEXT PRIMARY KEY,
    origin TEXT NOT NULL DEFAULT 'database',
    found_at TIMESTAMPTZ DEFAULT now(),
    added_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    checked_at TIMESTAMPTZ,
    reader TEXT
);
CREATE INDEX IF NOT EXISTS community_found ON communities (found_at);
CREATE INDEX IF NOT EXISTS community_schedule ON communities (coalesce(checked_at, added_at));
CREATE TABLE IF NOT EXISTS discovery_progress (
    username TEXT PRIMARY KEY,
    report_day DATE NOT NULL,
    last_source TEXT
);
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


async def initialize(pool: asyncpg.Pool) -> None:
    async with pool.acquire() as connection, connection.transaction():
        await connection.execute("SELECT pg_advisory_xact_lock(1856492025)")
        await connection.execute(SCHEMA)
