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

    def test_articles_and_url_tokens_are_not_requests(self):
        article = (
            "ИИС-3: что это, как работает, как открыть, условия | РБК Инвестиции\n"
            "https://www.rbc.ru/quote/news/article/659e5c1e9a794779c7f1fbac"
        )
        result = self.lead_filter.evaluate(article)
        self.assertFalse(result.matched)
        self.assertFalse(result.services)
        self.assertFalse(result.intents)
        for text in (
            "ИИС-3: условия https://www.rbc.ru/quote/news/article/123",
            "Можно ли создать интернет магазин в чат-ботах? Таким образом можно заказать товар. Приглашаем вас на наш курс",
            "Я ХОЧУ БОТА!!! Почему не получается? Давайте разберёмся. Заказчик должен уметь работать, ему нужна админка",
            "Почему умирают чат-боты? Предприниматель ищет самый дешевый вариант разработки чат-бота",
            "Новости сайта https://example.org/quote/news",
            "Нужен ли сайт малому бизнесу?",
            "Почему бизнесу нужен интернет-магазин",
            "Как заказать сайт и не переплатить",
            "Ищу информацию про ИИС",
            "Что нужно знать о создании сайта",
            "Как создать интернет-магазин: что нужно для старта",
        ):
            with self.subTest(text=text):
                self.assertFalse(self.lead_filter.match(text))

    def test_orders_with_references(self):
        for text in (
            "Нужен интернет-магазин как https://example.org/news",
            "Хочу заказать сайт для магазина",
            "Надо сделать магазин на Shopify",
            "Нужен магазин под ключ",
            "Хочу создать магазин в Telegram",
            "Нужен ИИ для обработки заявок",
            "Нужен личный кабинет для клиентов",
        ):
            with self.subTest(text=text):
                self.assertTrue(self.lead_filter.match(text))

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

    def test_promo_offers_and_editorial_posts_are_rejected(self):
        # Real reports: a cold SEO outreach ad and a Google Discover article.
        for text in (
            "🚀 Want to elevate your online presence effortlessly? BLACKHATSEOEXPERT is here "
            "to deliver top-tier, powerful content generation that boosts your rankings and "
            "drives organic traffic! Why choose us? Our content is designed to outrank "
            "competitors. Whether you need blog posts or website copy — we've got you covered. "
            "Act now! Contact me today on WhatsApp or add me on Skype. Don't miss out on this "
            "opportunity to dominate your niche. #SEOServices #BlackHatSEO",
            "💠 Google Discover без персонализации: как работает SDK и управление трендами. "
            "Технический разбор работы неперсонализированной ленты. Главные инсайты: "
            "неперсонализированный Discover — основной источник трафика. Итоговый чек-лист: "
            "что сделать после просмотра. Создайте систему правил вместо ТЗ.",
        ):
            with self.subTest(text=text):
                self.assertFalse(self.lead_filter.match(text))

    def test_ada_services_with_a_demand_signal_are_accepted(self):
        for text in (
            "Нужен лендинг для стоматологии, бюджет 100к",
            "Ищу разработчика интернет-магазина на WooCommerce, бюджет до 300к",
            "Нужна автоматизация в amoCRM и чат-бот для Telegram, бюджет 150к",
            "Нужен парсер Avito и интеграция с CRM, бюджет 80к",
            "Требуется сайт-визитка для автосервиса, бюджет 50к",
            "Ищу подрядчика на лендинг, ТЗ готово",
            "Кто может сверстать лендинг? Бюджет 30к",
            "Кто делает корпоративные сайты? Подскажите студию, бюджет 200к",
            "Ищу веб-студию для корпоративного сайта, бюджет 200к",
            "Нужна нейросеть для генерации контента, бюджет 100к",
            "Need a landing page for my course, budget 2000$",
        ):
            with self.subTest(text=text):
                self.assertTrue(self.lead_filter.match(text))

    def test_client_business_wording_is_not_a_stop_word(self):
        for text in (
            "Нужен сайт для онлайн-курса по Python, бюджет 100к",
            "Нужен лендинг для конференции, бюджет 60к",
            "Нужен сайт с нуля, бюджет 80к",
            "Нужен готовый сайт, бюджет 50к",
            "Нужен лендинг для вебинара, бюджет 40к",
            "Нужен лендинг для подкаста, бюджет 40к",
            "Нужен сайт для новостного портала, бюджет 120к",
            "We offer consulting services and need a website for our team, budget $3000",
        ):
            with self.subTest(text=text):
                self.assertTrue(self.lead_filter.match(text))

    def test_guides_without_a_clear_request_are_rejected(self):
        # A library overview: services are talked *about*, never requested.
        # Guides are caught by editorial markers and the length cap, not by
        # demanding a price (clients often do not know it yet).
        for text in (
            "asyncssh - асинхронный ssh клиент. Если вы будете искать альтернативу "
            "paramiko, то наткнетесь на asyncssh. Посмотрим примеры: обычный клиент, "
            "порт-форвардинг, sftp. Документация | Github | PyPi #библиотека",
            "Зачем нужен API и как он работает: разбираем примеры автоматизации через API.",
        ):
            with self.subTest(text=text):
                self.assertFalse(self.lead_filter.match(text))

    def test_clear_requests_without_a_price_are_accepted(self):
        # Default: no budget/spec required — a clear request is enough.
        self.assertTrue(self.lead_filter.match("Нужен сайт для стоматологии"))
        self.assertTrue(self.lead_filter.match("Ищу разработчика лендинга, есть ТЗ"))
        # Strict mode is opt-in.
        strict = LeadFilter(require_budget=True)
        self.assertFalse(strict.match("Нужен сайт для стоматологии"))
        self.assertTrue(strict.match("Нужен сайт для стоматологии, бюджет 100к"))

    def test_result_explains_why_a_post_matched(self):
        result = self.lead_filter.evaluate("Нужен лендинг для стоматологии, бюджет 100к")
        self.assertTrue(result.matched)
        self.assertEqual(result.services, ("лендинг",))
        self.assertEqual(result.intents, ("нуж",))
        self.assertEqual(result.budgets, ("бюджет",))
        self.assertEqual(result.excluded, ())
        self.assertEqual(result.providers, ())

    def test_custom_filters_replace_default_lists(self):
        lead_filter = LeadFilter.from_config({
            "services": ["сайт"],
            "intent": ["нужен"],
            "min_score": 2,
            "require_budget": False,
        })
        self.assertTrue(lead_filter.match("Нужен сайт"))
        self.assertFalse(lead_filter.match("Нужен парсер"))
        self.assertFalse(lead_filter.match("Ищу сайт"))  # custom intent replaces defaults

    def test_invalid_filter_config_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "min_score"):
            LeadFilter.from_config({"min_score": 0})
        with self.assertRaisesRegex(ValueError, "require_intent"):
            LeadFilter.from_config({"require_intent": "yes"})
        with self.assertRaisesRegex(ValueError, "require_budget"):
            LeadFilter.from_config({"require_budget": "yes"})
        with self.assertRaisesRegex(ValueError, "services"):
            LeadFilter.from_config({"services": "сайт"})

    def test_packaged_catalog_is_limited_to_project_sources(self):
        with patch.dict(os.environ, {"TG_BOT_SECRET_KEY": "1:dummy", "DATABASE_URL": "unused"}, clear=True):
            settings = Settings.from_env()
        self.assertTrue(settings.catalog_only)
        self.assertFalse(settings.queries or settings.directories or settings.sources)
        self.assertEqual({item["url"] for item in settings.catalog}, {
            "https://t.me/freelance_ads_group", "https://t.me/freelanceoffer",
            "https://t.me/freelancerai_it", "https://t.me/freelancerai_design",
            "https://t.me/design_work_freelance", "https://t.me/freelancehuntprojects",
        })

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
            self.assertTrue(settings.lead_filter.match("Нужен лендинг, бюджет 100к"))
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
        lead = replace(POST, message_id=12, task="Нужен лендинг для стоматологии, бюджет 100к")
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

        old = replace(POST, source="https://t.me/partner_bass_biznes_start/736")
        database.delivery = Delivery(old, 0)
        await deliver_recipient(bot, database, "@alice", LeadFilter(), {"example"})
        self.assertEqual(database.delivered_calls[-1], ("@alice", Delivery(old, 0), True))
        bot.get_chat.assert_not_awaited()

        database.delivery = Delivery(POST, 0)
        bot.get_chat.return_value = Mock(type="private", username="alice")
        with patch("tg_clients_parser.tg.bot.DELIVERY_PAUSE", 0):
            await deliver_recipient(bot, database, "@alice", LeadFilter(), {"example"})
        bot.send_message.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
