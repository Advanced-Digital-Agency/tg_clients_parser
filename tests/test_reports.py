import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import os
from tempfile import TemporaryDirectory
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from aiogram import Bot
from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import SendMessage
from aiogram.types import Update
import asyncpg
from telethon import types, utils

from tg_clients_parser.config import Settings
from tg_clients_parser.db import Database
from tg_clients_parser.discovery import discover, seed
from tg_clients_parser.tg.bot import MOSCOW, deliver_daily
from tg_clients_parser.main import collect_posts, collect_source, monitor, run, scan_configured, wait_for_wakeup
from tg_clients_parser.models import Post, Source, SourceUnavailable
from tg_clients_parser.tg.bot import Trigger, create_dispatcher, deliver_recipient, report_parts
from tg_clients_parser.tg.parser import TelegramParser

DATE = datetime(2026, 1, 2, 22, 30, tzinfo=timezone.utc)
PEER = utils.get_peer_id(types.PeerChannel(456))
POST = Post(PEER, 10, DATE, "Клиент", "Нужен сайт", "https://t.me/example/10")


async def stream(*posts: Post) -> AsyncIterator[Post]:
    for post in posts:
        yield post


class ReportTests(unittest.IsolatedAsyncioTestCase):
    def test_settings_validate_and_normalize_usernames_and_sources(self):
        values = {
            "TG_BOT_SECRET_KEY": "1:secret",
            "DATABASE_URL": "postgresql://test",
            "REPORT_FREQUENCY_HOUR": "0.5",
            "REPORT_FOR": '["@Alice", "@ALICE", "@bob"]',
            "SOURCES": '["@ignored"]',
        }
        with TemporaryDirectory() as folder, patch.dict(os.environ, values, clear=True):
            path = Path(folder) / "config.json"
            path.write_text(json.dumps({"sources": ["@Example", "https://t.me/s/example/10", "https://t.me/+invite"]}))
            os.environ["DISCOVERY_CONFIG"] = str(path)
            settings = Settings.from_env()
            self.assertEqual(settings.interval_seconds, 1800)
            self.assertEqual(settings.recipients, ("@alice", "@bob"))
            self.assertEqual(settings.sources, (Source.parse("@example"), Source.parse("t.me/+invite")))
        with patch.dict(os.environ, {**values, "REPORT_FREQUENCY_HOUR": "nan"}, clear=True):
            with self.assertRaisesRegex(ValueError, "positive"):
                Settings.from_env()

    def test_report_contains_moscow_date_and_splits_large_tasks(self):
        post = replace(POST, task="🐈" * 3000)
        parts = report_parts(post)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(part.encode("utf-16-le")) <= 8192 for part in parts))
        self.assertEqual(
            "".join(parts),
            "Имя клиента - Клиент\nДата и время публикации - 03.01.2026 01:30:00 (МСК)\n"
            f"Задача - {post.task}\nИсточник - https://t.me/example/10",
        )

    async def test_only_allowlisted_private_start_registers(self):
        database = Mock(register=AsyncMock(), chat_id=AsyncMock(return_value=None))
        trigger = Trigger()
        woken = trigger.channel()
        dispatcher = create_dispatcher(database, ("@alice",), trigger)
        bot = Bot("123:dummy")
        bot.session = AsyncMock()
        async def send_start(username, chat_type="private"):
            update = Update.model_validate({
                "update_id": 1,
                "message": {
                    "message_id": 1, "date": 1768694400, "text": "/start",
                    "chat": {"id": 99, "type": chat_type},
                    "from": {"id": 99, "is_bot": False, "first_name": "User", "username": username},
                },
            }, context={"bot": bot})
            await dispatcher.feed_update(bot, update)
        await send_start("Other")
        await send_start("Alice", "group")
        database.register.assert_not_awaited()
        bot.session.assert_not_awaited()
        self.assertFalse(woken.is_set())
        # The first /start only subscribes; it must not trigger anything.
        await send_start("ALICE")
        database.register.assert_awaited_once_with("@alice", 99)
        bot.session.assert_awaited_once()
        self.assertFalse(woken.is_set())
        # A later /start targets only this recipient.
        database.chat_id.return_value = 99
        await send_start("ALICE")
        self.assertTrue(woken.is_set())
        self.assertEqual(trigger.take_targets(), ("@alice",))

    async def test_telegram_reads_standard_history_and_normalizes_channel_identity(self):
        client = Mock(
            is_connected=Mock(return_value=True), is_user_authorized=AsyncMock(return_value=True),
            get_entity=AsyncMock(return_value=types.Channel(
                id=456, title="Example", photo=types.ChatPhotoEmpty(), date=DATE, username="example",
            )),
            iter_messages=Mock(return_value=stream(SimpleNamespace(
                id=10, message="Нужен сайт", post_author="Клиент", sender=None, date=DATE,
            ), types.MessageService(
                9, types.PeerChannel(456), DATE, types.MessageActionChannelCreate("Example"),
            ))),
        )
        reader = TelegramParser(client)
        posts = [post async for post in reader.posts(Source.parse("@example"))]
        self.assertEqual(posts[0], POST)
        self.assertEqual((posts[1].message_id, posts[1].task), (9, ""))
        client.get_entity.assert_awaited_once_with("@example")

    async def test_failure_falls_back_and_checkpoint_advances_only_on_complete_scan(self):
        async def unavailable(_source):
            async for post in stream(POST):
                yield post
            raise SourceUnavailable("history unavailable")

        database = Mock(position=AsyncMock(return_value=0), save=AsyncMock(), advance=AsyncMock())
        source = Source.parse("@example")
        telegram = Mock(posts=unavailable)
        browser = Mock(posts=Mock(side_effect=lambda source, reader: stream(POST)))
        await collect_source(database, source, ("@alice",), telegram, browser)
        browser.posts.assert_called_once_with(source, reader="preview")
        database.advance.assert_awaited_once_with("preview", PEER, 10)

        database.reset_mock()
        database.position.return_value = 10
        await collect_posts(database, "preview", stream(POST), ("@alice",))
        database.save.assert_not_awaited()

    async def test_service_stops_dispatcher_before_closing_bot_on_cancellation(self):
        started = asyncio.Event()
        stopped = asyncio.Event()
        bot = Mock(me=AsyncMock(), context=Mock(return_value=AsyncMock()))

        async def poll(*args, **kwargs):
            started.set()
            await stopped.wait()

        async def stop_polling():
            bot.context.return_value.__aexit__.assert_not_awaited()
            stopped.set()

        async def report(*args):
            await asyncio.Event().wait()

        dispatcher = Mock(start_polling=AsyncMock(side_effect=poll), stop_polling=AsyncMock(side_effect=stop_polling))
        settings = Settings("1:dummy", "unused", 3600, (), (), None, None, "unused", None, None)
        with patch("tg_clients_parser.main.Bot", return_value=bot), \
                patch("tg_clients_parser.main.asyncpg.create_pool", return_value=AsyncMock()), \
                patch.object(Database, "initialize", AsyncMock()), \
                patch("tg_clients_parser.main.monitor", new=report), \
                patch("tg_clients_parser.main.create_dispatcher", return_value=dispatcher), \
                patch("tg_clients_parser.main.scheduled_reports", new=report):
            task = asyncio.create_task(run(settings))
            await asyncio.wait_for(started.wait(), 2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        dispatcher.stop_polling.assert_awaited_once()

    async def test_configured_scans_continue_during_slow_delivery(self):
        from tg_clients_parser.main import scheduled_reports

        settings = SimpleNamespace(sources=(Source.parse("@example"),), recipients=("@alice",), interval_seconds=0.01)
        initial = asyncio.Event()
        delivering = asyncio.Event()
        rescanned = asyncio.Event()

        async def deliver(*args):
            delivering.set()
            await asyncio.Event().wait()

        async def collect(*args, **kwargs):
            if delivering.is_set():
                rescanned.set()
            return "telegram"

        with patch("tg_clients_parser.main.collect_source", collect), patch("tg_clients_parser.main.deliver_recipient", deliver):
            tasks = [
                asyncio.create_task(scan_configured(AsyncMock(), settings, Mock(), Mock(), initial, asyncio.Event())),
                asyncio.create_task(scheduled_reports(Mock(), AsyncMock(), settings, initial, Trigger())),
            ]
            try:
                await asyncio.wait_for(rescanned.wait(), 2)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    async def test_scheduler_uses_configured_interval_and_repeats(self):
        settings = SimpleNamespace(sources=(Source.parse("@example"),), recipients=(), interval_seconds=1800)
        collect = AsyncMock()
        wait = AsyncMock(side_effect=[False, asyncio.CancelledError()])
        with patch("tg_clients_parser.main.collect_source", collect), \
                patch("tg_clients_parser.main.monotonic", return_value=0), \
                patch("tg_clients_parser.main.wait_for_wakeup", wait):
            with self.assertRaises(asyncio.CancelledError):
                await scan_configured(AsyncMock(), settings, Mock(), Mock(), asyncio.Event(), asyncio.Event())
        self.assertEqual(collect.await_count, 2)
        self.assertEqual([call.args[1] for call in wait.await_args_list], [1800, 1800])

    async def test_start_wakes_every_worker_immediately(self):
        trigger = Trigger()
        channels = [trigger.channel(), trigger.channel()]
        waiters = [asyncio.create_task(wait_for_wakeup(event, 3600)) for event in channels]
        await asyncio.sleep(0)
        trigger.set()
        self.assertEqual(await asyncio.wait_for(asyncio.gather(*waiters), 2), [True, True])
        self.assertTrue(all(not event.is_set() for event in channels))
        self.assertFalse(await wait_for_wakeup(channels[0], 0.01))
        self.assertIsNone(trigger.take_targets())  # bulk wakeup means everyone

    async def test_start_delivers_only_to_the_sender(self):
        from tg_clients_parser.main import scheduled_reports

        settings = SimpleNamespace(recipients=("@alice", "@bob"), interval_seconds=3600)
        trigger = Trigger()
        initial = asyncio.Event()
        initial.set()
        delivered = []
        calls = 0
        parked = asyncio.Event()
        personal = asyncio.Event()

        async def deliver(bot, database, username, lead_filter=None):
            nonlocal calls
            calls += 1
            delivered.append(username)
            if calls == 2:
                parked.set()
            elif calls == 3:
                personal.set()

        with patch("tg_clients_parser.main.deliver_recipient", deliver), \
                patch("tg_clients_parser.main.DELIVERY_PAUSE", 0):
            task = asyncio.create_task(scheduled_reports(Mock(), AsyncMock(), settings, initial, trigger))
            try:
                await asyncio.wait_for(parked.wait(), 2)
                delivered.clear()
                trigger.set("@alice")
                await asyncio.wait_for(personal.wait(), 2)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(delivered, ["@alice"])


@unittest.skipUnless(os.getenv("TEST_DATABASE_URL"), "set TEST_DATABASE_URL for PostgreSQL integration checks")
class PostgreSQLTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        url = os.environ["TEST_DATABASE_URL"]
        schema = "test_reports_" + uuid4().hex
        admin = await asyncpg.connect(url)
        self.addAsyncCleanup(admin.close)
        await admin.execute(f"CREATE SCHEMA {schema}")
        self.addAsyncCleanup(admin.execute, f"DROP SCHEMA {schema} CASCADE")
        self.pool = await asyncpg.create_pool(url, min_size=1, max_size=3, server_settings={"search_path": schema})
        self.addAsyncCleanup(self.pool.close)
        self.database = Database(self.pool)
        await self.database.initialize()

    async def test_discovery_seeds_searches_and_revisits_stored_sources(self):
        with patch.dict(os.environ, {"TG_BOT_SECRET_KEY": "1:dummy", "DATABASE_URL": "unused"}, clear=True):
            settings = Settings.from_env()
        self.assertEqual(len(settings.catalog), len({item["url"] for item in settings.catalog}))
        self.assertTrue({"BY", "RU"} <= {item.get("country") for item in settings.catalog})
        settings = replace(settings, queries=("jobs",), directories=())
        await self.database.save(POST, ())
        await seed(self.database, settings)
        self.assertEqual(await self.pool.fetchval("SELECT count(*) FROM communities WHERE origin = 'regional'"), 28)
        due = await self.database.communities.due(3600, ["@example"])
        self.assertEqual({row["source"] for row in due[:28]}, {
            Source.parse(item["url"]).value for item in settings.catalog if item.get("country")
        })
        self.assertTrue(await self.pool.fetchval(
            "SELECT count(*) > 2500 FROM communities WHERE origin = 'catalog'"
        ))
        await self.pool.execute("DELETE FROM communities WHERE origin IN ('catalog', 'regional')")
        chat = types.Channel(id=123, title="Jobs", photo=types.ChatPhotoEmpty(), date=DATE, username="JobsChat")
        client = AsyncMock(return_value=SimpleNamespace(chats=[chat]))
        client.is_connected = Mock(return_value=True)
        client.iter_dialogs = Mock(return_value=stream(SimpleNamespace(entity=types.Channel(
            id=124, title="Dialogs", photo=types.ChatPhotoEmpty(), date=DATE, username="dialogs",
        ))))
        await discover(self.database, settings, TelegramParser(client), None)
        self.assertEqual(client.await_args.args[0].q, "jobs")
        store = self.database.communities
        await store.add(["@stored"], "database")
        post = replace(POST, message_id=11, task="t.me/s/FooChat/15 t.me/+secret",
                       links=("https://t.me/OtherChat",))
        await collect_posts(self.database, "preview", stream(post), ())
        due = {row["source"] for row in await store.due(3600, [])}
        self.assertEqual(due, {"@example", "@jobschat", "@dialogs", "@stored", "@foochat", "@otherchat"})
        await store.checked("@stored", None)
        await store.checked("@foochat", "preview")
        self.assertEqual(len(await store.due(3600, ["@example"])), 3)
        self.assertEqual(len(await Database(self.pool).communities.due(0, [])), 6)

    async def test_monitor_follows_new_links_and_retries_failed_sources(self):
        settings = Settings("1:dummy", "unused", 3600, (), (), None, None, "unused", None, None)
        await self.database.communities.add(["@broken", "@example"], "database")

        async def posts(source):
            if source.value == "@broken":
                raise SourceUnavailable("no history")
            if source.value == "@example":
                yield replace(POST, task="Нужен сайт https://t.me/related")
            else:
                yield replace(POST, peer_id=PEER - 1, source="https://t.me/related/10")

        browser = Mock(posts=lambda source, reader: posts(source), public_community=AsyncMock(return_value=False))
        telegram = Mock(client=None, posts=posts)
        with patch("tg_clients_parser.main.wait_for_wakeup", AsyncMock(side_effect=asyncio.CancelledError)):
            with self.assertRaises(asyncio.CancelledError):
                await monitor(self.database, settings, telegram, browser, asyncio.Event())
        rows = await self.pool.fetch("SELECT source, reader FROM communities WHERE checked_at IS NOT NULL")
        self.assertEqual(dict(rows), {"@broken": None, "@example": "telegram", "@related": "telegram"})
        self.assertEqual(len(await self.database.communities.due(0, [])), 3)
        self.assertEqual(await self.pool.fetchval("SELECT count(*) FROM posts"), 2)

    async def test_daily_summary_retries_parts_and_includes_empty_days(self):
        today = datetime.now(MOSCOW).date()
        store = self.database.communities
        await store.start_day("@alice", today)
        await self.database.register("@alice", 42)
        await store.add([f"@group{i:02}" for i in range(52)], "search")
        await store.add(["@unknown"], "post", False)
        bot = AsyncMock()
        bot.get_chat.return_value = SimpleNamespace(type="private", username="alice")
        bot.send_message.side_effect = [None, OSError()]
        with patch("tg_clients_parser.tg.bot.asyncio.sleep", AsyncMock()):
            with self.assertRaises(OSError):
                await deliver_daily(bot, self.database, "@alice", today + timedelta(days=1))
            bot.send_message.side_effect = None
            await deliver_daily(bot, Database(self.pool), "@alice", today + timedelta(days=2))
            await deliver_daily(bot, self.database, "@alice", today + timedelta(days=2))
        messages = [call.args[1] for call in bot.send_message.await_args_list]
        self.assertEqual(len(messages), 4)
        self.assertEqual(messages[1], messages[2])
        self.assertIn("@group51", messages[2])
        self.assertNotIn("@group00", messages[2])
        self.assertNotIn("@unknown", "".join(messages))
        self.assertIn("Новых источников нет", messages[3])

    async def test_only_new_posts_queue_and_deliver_even_across_readers_and_restarts(self):
        await asyncio.gather(
            collect_posts(self.database, "telegram", stream(POST), ("@alice", "@bob")),
            collect_posts(self.database, "preview", stream(POST), ("@alice", "@bob")),
        )
        await self.database.save(POST, ("@other",))
        self.assertEqual(await self.pool.fetchval("SELECT count(*) FROM posts"), 1)
        self.assertEqual(await self.pool.fetchval("SELECT count(*) FROM report_deliveries"), 2)
        await self.database.register("@alice", 99)
        await self.database.register("@bob", 100)

        bot = Mock(
            get_chat=AsyncMock(return_value=SimpleNamespace(type="private", username="imposter")),
            send_message=AsyncMock(),
        )
        await deliver_recipient(bot, self.database, "@alice")
        bot.send_message.assert_not_awaited()

        bot.get_chat.return_value.username = "Alice"
        bot.send_message.side_effect = TelegramNetworkError(method=SendMessage(chat_id=99, text="x"), message="test")
        await deliver_recipient(bot, self.database, "@alice")
        self.assertEqual(await self.pool.fetchval("SELECT count(*) FROM report_deliveries WHERE delivered_at IS NULL"), 2)

        bot.send_message.side_effect = None
        bot.send_message.reset_mock()
        with patch("tg_clients_parser.tg.bot.asyncio.sleep", AsyncMock()):
            await deliver_recipient(bot, Database(self.pool), "@alice")
            await deliver_recipient(bot, Database(self.pool), "@alice")
        bot.send_message.assert_awaited_once()
        chat_id, report = bot.send_message.await_args.args
        self.assertEqual(chat_id, 99)
        self.assertIn("Нужен сайт", report)
        self.assertEqual(await self.pool.fetchval("SELECT count(*) FROM report_deliveries WHERE delivered_at IS NULL"), 1)
