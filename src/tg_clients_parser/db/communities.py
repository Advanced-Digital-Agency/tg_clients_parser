from datetime import date

import asyncpg


class Communities:
    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

    async def add(self, sources, origin: str, confirmed: bool = True) -> None:
        if sources:
            await self.pool.execute(
                """INSERT INTO communities (source, origin, found_at)
                   SELECT DISTINCT value, $2, CASE WHEN $3 THEN now() END
                   FROM unnest($1::text[]) AS value
                   ON CONFLICT (source) DO UPDATE SET found_at = excluded.found_at,
                       origin = excluded.origin
                   WHERE communities.found_at IS NULL AND excluded.found_at IS NOT NULL""",
                list(sources), origin, confirmed,
            )

    async def due(self, interval: float, configured: list[str], allowed: list[str] | None = None):
        return await self.pool.fetch(
            """SELECT source, found_at FROM communities
               WHERE source <> ALL($1::text[])
                 AND ($3::text[] IS NULL OR source = ANY($3::text[]))
                 AND (checked_at IS NULL OR checked_at <= now() - $2 * interval '1 second')
               ORDER BY coalesce(checked_at, added_at), source LIMIT 50""", configured, interval, allowed,
        )

    async def checked(self, value: str, reader: str | None) -> None:
        await self.pool.execute(
            """UPDATE communities SET checked_at = now(), reader = $2,
                   found_at = CASE WHEN $2::text IS NOT NULL THEN coalesce(found_at, now()) ELSE found_at END
               WHERE source = $1""", value, reader,
        )

    async def start_day(self, username: str, today: date) -> None:
        await self.pool.execute(
            """INSERT INTO discovery_progress (username, report_day) VALUES ($1, $2)
               ON CONFLICT DO NOTHING""", username, today,
        )

    async def daily_part(self, username: str, today: date, send) -> bool:
        # Lock only this recipient. Commit each successful part independently.
        async with self.pool.acquire() as conn, conn.transaction():
            progress = await conn.fetchrow(
                """SELECT report_day, last_source FROM discovery_progress
                   WHERE username = $1 AND report_day < $2 FOR UPDATE SKIP LOCKED""", username, today,
            )
            if not progress:
                return False
            day, last = progress
            # The daily summary reports on the previous Moscow day and advances
            # strictly one day at a time; see daily_reports().
            rows = await conn.fetch(
                """SELECT source FROM communities
                   WHERE found_at >= $1::date::timestamp AT TIME ZONE 'Europe/Moscow'
                     AND found_at < ($1::date + 1)::timestamp AT TIME ZONE 'Europe/Moscow'
                     AND source > coalesce($2, '')
                   ORDER BY source LIMIT 51""", day, last,
            )
            lines = [f"Новые каналы и группы за {day:%d.%m.%Y} (МСК)"]
            if not rows:
                lines.append("Новых источников нет.")
            for row in rows[:50]:
                value = row["source"]
                lines.append("Закрытая группа" if value.startswith("https://t.me/+") else value[:38])
            await send("\n".join(lines))
            await conn.execute(
                """UPDATE discovery_progress SET report_day = report_day + $2::integer,
                       last_source = $3 WHERE username = $1""",
                username, int(len(rows) <= 50), rows[49]["source"] if len(rows) > 50 else None,
            )
            return True
