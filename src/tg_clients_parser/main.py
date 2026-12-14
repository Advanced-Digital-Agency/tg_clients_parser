import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, aclosing
from datetime import datetime
from functools import partial
import logging
from time import monotonic

from aiogram import Bot
import asyncpg
from telethon import TelegramClient

from .config import Settings
from .db import Database
from .discovery import discover, links, seed
from .filters import LeadFilter
from .models import Post, Source, SourceUnavailable
from .playwrite.parser import BrowserParser
from .tg.bot import MOSCOW, Trigger, create_dispatcher, deliver_daily, deliver_recipient
from .tg.parser import TelegramParser

LOG = logging.getLogger(__name__)


async def collect_posts(
    database: Database, reader: str, posts: AsyncIterator[Post], recipients: tuple[str, ...],
    automatic: bool = False, lead_filter: LeadFilter | None = None,
) -> None:
    seen = 0
    filtered = 0
    newest = None
    async with aclosing(posts):
        async for post in posts:
            if newest is None:
                newest = post
                position = await database.position(reader, post.peer_id)
            if post.peer_id != newest.peer_id:
                raise SourceUnavailable("Source changed during the scan")
            if post.message_id <= position:
                break
            candidates = links("\n".join((post.task, *post.links)))
            if candidates:
                await database.communities.add(candidates, "post", False)
            if post.task and (lead_filter is None or lead_filter.match(post.task)):
                await database.save(post, recipients)
            elif post.task:
                filtered += 1
            seen += 1
            if automatic and not position and seen >= 30:
                break
    if newest is not None:
        await database.advance(reader, newest.peer_id, newest.message_id)
    if filtered:
        LOG.debug("Filtered out %d irrelevant posts from %s", filtered, reader)


async def collect_source(
    database: Database, source: Source, recipients: tuple[str, ...],
    telegram: TelegramParser, browser: BrowserParser,
    automatic: bool = False, confirmed: bool = False, lead_filter: LeadFilter | None = None,
) -> str | None:
    readers = (
        ("telegram", telegram.posts),
        ("preview", partial(browser.posts, reader="preview")),
        ("web", partial(browser.posts, reader="web")),
    )
    failures = []
    landing = False
    for reader, read in readers:
        if automatic and reader == "web" and source.username and not confirmed:
            landing = await browser.public_community(source)
            if not landing:
                break
        try:
            await collect_posts(database, reader, read(source), recipients, automatic, lead_filter)
            return reader
        except SourceUnavailable as exc:
            failures.append(f"{reader} ({exc})")
    if landing or (automatic and confirmed and source.username and await browser.public_community(source)):
        return "landing"
    LOG.warning("Could not read %s via %s", source.label, ", ".join(failures))


async def wait_for_wakeup(trigger: asyncio.Event, timeout: float) -> bool:
    """Wait for the interval, returning early when /start asks for an immediate pass."""
    try:
        await asyncio.wait_for(trigger.wait(), timeout)
    except asyncio.TimeoutError:
        return False
    trigger.clear()
    return True


async def scan_configured(database, settings, telegram, browser, initial_scan: asyncio.Event, trigger: asyncio.Event):
    lead_filter = getattr(settings, "lead_filter", None)
    while True:
        started = monotonic()
        for source in settings.sources:
            try:
                reader = await collect_source(
                    database, source, settings.recipients, telegram, browser, lead_filter=lead_filter,
                )
                await database.communities.checked(source.value, reader)
            except Exception:
                LOG.exception("Configured source scan failed for %s", source.label)
        initial_scan.set()
        await wait_for_wakeup(trigger, max(0, settings.interval_seconds - (monotonic() - started)))


async def scheduled_reports(
    bot: Bot, database: Database, settings: Settings, initial_scan: asyncio.Event, trigger: asyncio.Event,
) -> None:
    await initial_scan.wait()
    lead_filter = getattr(settings, "lead_filter", None)
    while True:
        started = monotonic()
        results = await asyncio.gather(*(
            deliver_recipient(bot, database, username, lead_filter) for username in settings.recipients
        ), return_exceptions=True)
        for username, result in zip(settings.recipients, results):
            if isinstance(result, Exception):
                LOG.error("Delivery to %s failed (%s)", username, type(result).__name__)
        await wait_for_wakeup(trigger, max(0, settings.interval_seconds - (monotonic() - started)))


async def monitor(database, settings, telegram, browser, trigger: asyncio.Event):
    seeded = False
    configured = [source.value for source in settings.sources]
    lead_filter = getattr(settings, "lead_filter", None)
    next_search = 0
    while True:
        try:
            if not seeded:
                await seed(database, settings)
                seeded = True
            if monotonic() >= next_search:
                next_search = monotonic() + settings.interval_seconds
                await discover(database, settings, telegram, browser)
            rows = await database.communities.due(settings.interval_seconds, configured)
            if not rows:
                if await wait_for_wakeup(trigger, min(60, settings.interval_seconds)):
                    next_search = 0
            for row in rows:
                value = row["source"]
                reader = None
                try:
                    source = Source.parse(value)
                    reader = await collect_source(
                        database, source, settings.recipients, telegram, browser,
                        automatic=True, confirmed=row["found_at"] is not None, lead_filter=lead_filter,
                    )
                except Exception:
                    LOG.exception("Community scan failed")
                await database.communities.checked(value, reader)
        except Exception:
            LOG.exception("Discovery interrupted, retrying in one minute")
            await asyncio.sleep(60)


async def daily_reports(bot, database, settings):
    while True:
        today = datetime.now(MOSCOW).date()
        results = await asyncio.gather(*(
            deliver_daily(bot, database, username, today) for username in settings.recipients
        ), return_exceptions=True)
        for username, result in zip(settings.recipients, results):
            if isinstance(result, Exception):
                LOG.error("Daily delivery to %s failed (%s)", username, type(result).__name__)
        await asyncio.sleep(60)


async def run(settings: Settings) -> None:
    async with AsyncExitStack() as resources:
        pool = await resources.enter_async_context(
            asyncpg.create_pool(settings.database_url, min_size=1, max_size=5),
        )
        database = Database(pool)
        await database.initialize()
        bot = await resources.enter_async_context(Bot(settings.bot_token).context())
        await bot.me()
        client = None
        if settings.api_id:
            client = TelegramClient(
                settings.session, settings.api_id, settings.api_hash, flood_sleep_threshold=0,
            )
            resources.push_async_callback(client.disconnect)

        telegram = TelegramParser(client)
        browser = BrowserParser(resources, settings.browser_profile, settings.browser_executable)
        trigger = Trigger()
        scan_trigger, report_trigger, monitor_trigger = (
            trigger.channel(), trigger.channel(), trigger.channel(),
        )
        dispatcher = create_dispatcher(database, settings.recipients, trigger)
        polling = asyncio.create_task(
            dispatcher.start_polling(bot, handle_as_tasks=False, close_bot_session=False),
        )
        initial_scan = asyncio.Event()
        workers = (
            asyncio.create_task(
                scan_configured(database, settings, telegram, browser, initial_scan, scan_trigger),
            ),
            asyncio.create_task(scheduled_reports(bot, database, settings, initial_scan, report_trigger)),
            asyncio.create_task(monitor(database, settings, telegram, browser, monitor_trigger)),
            asyncio.create_task(daily_reports(bot, database, settings)),
        )
        try:
            done, _ = await asyncio.wait((polling, *workers), return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for worker in workers:
                worker.cancel()
            if not polling.done():
                try:
                    await dispatcher.stop_polling()
                except RuntimeError:
                    # Cancellation can arrive before the polling task starts.
                    polling.cancel()
            await asyncio.gather(polling, *workers, return_exceptions=True)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        settings = Settings.from_env()
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    asyncio.run(run(settings))


if __name__ == "__main__":
    main()
