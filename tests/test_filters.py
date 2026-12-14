from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, Mock, patch

from tg_clients_parser.config import Settings
from tg_clients_parser.db import Delivery
from tg_clients_parser.filters import LeadFilter
from tg_clients_parser.main import collect_posts
from tg_clients_parser.models import Post
from tg_clients_parser.tg.bot import deliver_recipient

DATE = datetime(2026, 1, 2, 22, 30, tzinfo=timezone.utc)
POST = Post(-1001, 10, DATE, "Клиент", "Нужен сайт", "https://t.me/example/10")


async def stream(*posts: Post) -> AsyncIterator[Post]:
    for post in posts:
        yield post


class LeadFilterTests(unittest.TestCase):
    def setUp(self):
        self.lead_filter = LeadFilter()

    def test_junk_and_irrelevant_posts_are_rejected(self):
        for text in (
            "https://github.com/shahraizali/awesome-django",
            "Awesome Django: https://github.com/shahraizali/awesome-django",
            "Вакансия: разработчик сайтов, зарплата 200к",
            "Ищу курс по созданию сайтов",
            "Ищу книгу по созданию сайтов",
            "Ищу статью по автоматизации",
            "Нужен наставник по веб-разработке",
            "Разработка сайтов под ключ. Оказываю услуги, беру заказы.",
            "Продам готовый сайт на Tilda",
            "Ищу frontend-разработчика",
            "Ищу работу веб-разработчиком",
        ):
            with self.subTest(text=text):
                self.assertFalse(self.lead_filter.match(text))

    def test_ada_services_with_a_demand_signal_are_accepted(self):
        for text in (
            "Нужен лендинг для стоматологии, бюджет 100к",
            "Ищу разработчика интернет-магазина на WooCommerce",
            "Нужна автоматизация в amoCRM и чат-бот для Telegram",
            "Нужен парсер Avito и интеграция с CRM",
            "Требуется сайт-визитка для автосервиса",
            "Ищу подрядчика на лендинг, ТЗ готово",
            "Кто может сверстать лендинг?",
            "Кто делает корпоративные сайты? Подскажите студию",
            "Ищу веб-студию для корпоративного сайта",
            "Нужна нейросеть для генерации контента",
            "Need a landing page for my course, budget 2000$",
        ):
            with self.subTest(text=text):
                self.assertTrue(self.lead_filter.match(text))

    def test_client_business_wording_is_not_a_stop_word(self):
        for text in (
            "Нужен сайт для онлайн-курса по Python",
            "Нужен лендинг для конференции",
            "Нужен сайт с нуля",
            "Нужен готовый сайт",
        ):
            with self.subTest(text=text):
                self.assertTrue(self.lead_filter.match(text))

    def test_result_explains_why_a_post_matched(self):
        result = self.lead_filter.evaluate("Нужен лендинг для стоматологии")
        self.assertTrue(result.matched)
        self.assertEqual(result.services, ("лендинг",))
        self.assertEqual(result.intents, ("нуж",))
        self.assertEqual(result.excluded, ())
        self.assertEqual(result.providers, ())

    def test_custom_filters_replace_default_lists(self):
        lead_filter = LeadFilter.from_config({
            "services": ["сайт"],
            "intent": ["нужен"],
            "min_score": 2,
        })
        self.assertTrue(lead_filter.match("Нужен сайт"))
        self.assertFalse(lead_filter.match("Нужен парсер"))
        self.assertFalse(lead_filter.match("Ищу сайт"))  # custom intent replaces defaults

    def test_invalid_filter_config_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "min_score"):
            LeadFilter.from_config({"min_score": 0})
        with self.assertRaisesRegex(ValueError, "require_intent"):
            LeadFilter.from_config({"require_intent": "yes"})
        with self.assertRaisesRegex(ValueError, "services"):
            LeadFilter.from_config({"services": "сайт"})

    def test_settings_read_custom_filters_from_discovery_json(self):
        values = {
            "TG_BOT_SECRET_KEY": "1:secret",
            "DATABASE_URL": "postgresql://test",
            "REPORT_FOR": "[]",
        }
        with TemporaryDirectory() as folder, patch.dict(os.environ, values, clear=True):
            path = Path(folder) / "config.json"
            path.write_text(json.dumps({
                "sources": [],
                "filters": {"services": ["лендинг"], "intent": ["нужен"]},
            }), encoding="utf-8")
            os.environ["DISCOVERY_CONFIG"] = str(path)
            settings = Settings.from_env()
            self.assertTrue(settings.lead_filter.match("Нужен лендинг"))
            self.assertFalse(settings.lead_filter.match("Нужен сайт"))


class FilterIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_collect_posts_saves_only_relevant_posts(self):
        database = Mock(
            position=AsyncMock(return_value=0),
            save=AsyncMock(),
            advance=AsyncMock(),
            communities=Mock(add=AsyncMock()),
        )
        junk = replace(POST, message_id=11, task="https://github.com/shahraizali/awesome-django")
        lead = replace(POST, message_id=12, task="Нужен лендинг для стоматологии")
        await collect_posts(
            database, "preview", stream(junk, lead), ("@alice",), lead_filter=LeadFilter(),
        )
        database.save.assert_awaited_once()
        self.assertEqual(database.save.await_args.args[0].message_id, 12)

    async def test_delivery_skips_queued_posts_rejected_by_the_filter(self):
        junk = replace(POST, task="https://github.com/shahraizali/awesome-django")

        class FakeDatabase:
            def __init__(self):
                self.delivery = Delivery(junk, 0)
                self.delivered_calls = []

            async def chat_id(self, username):
                return 99

            @asynccontextmanager
            async def claim(self, username):
                delivery, self.delivery = self.delivery, None
                yield None, delivery

            async def delivered(self, connection, username, delivery, complete):
                self.delivered_calls.append((username, delivery, complete))

        database = FakeDatabase()
        bot = Mock(get_chat=AsyncMock(), send_message=AsyncMock())
        await deliver_recipient(bot, database, "@alice", LeadFilter())
        self.assertEqual(database.delivered_calls, [("@alice", Delivery(junk, 0), True)])
        bot.get_chat.assert_not_awaited()
        bot.send_message.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
