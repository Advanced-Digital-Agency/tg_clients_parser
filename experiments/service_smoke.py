"""Exercise the service with a loopback Bot API, Chromium, and test PostgreSQL."""

import asyncio
import logging
import os
from unittest.mock import patch
from uuid import uuid4

import asyncpg
from aiogram import Bot
from aiogram.methods import GetMe
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiohttp import web

from tg_clients_parser.config import Settings
from tg_clients_parser.main import run
from tg_clients_parser.models import Source
from tg_clients_parser.playwrite.parser import BrowserParser

PREVIEW = """
<section class="tgme_channel_history">
  <div class="tgme_widget_message" data-post="example/10" data-view="eyJjIjotNDU2LCJwIjoxMH0">
    <span class="tgme_widget_message_owner_name">Client</span>
    <div class="tgme_widget_message_text">Нужен<br>сайт</div>
    <a class="tgme_widget_message_date" href="https://t.me/example/10">
      <time datetime="2026-01-02T22:30:00+00:00"></time>
    </a>
  </div>
</section>
"""


async def smoke():
    url = os.environ["TEST_DATABASE_URL"]
    logging.basicConfig(level=logging.INFO)
    token = "123:fixture"
    bot_user = {"id": 123, "is_bot": True, "first_name": "Test", "username": "fixture_bot"}
    chat = {"id": 29, "type": "private", "username": "fixture_user", "first_name": "Test"}
    inserted_start = False
    reports = []
    got_report = asyncio.Event()

    async def api(request):
        nonlocal inserted_start
        method = request.match_info["method"]
        if method == "getMe":
            result = {
                key: False for key, field in GetMe.__returning__.model_fields.items() if field.annotation is bool
            } | bot_user
        elif method == "getUpdates":
            if inserted_start:
                await asyncio.sleep(0.3)
                result = []
            else:
                inserted_start = True
                result = [{"update_id": 1, "message": {
                    "message_id": 1, "date": 1768694400, "text": "/start", "chat": chat,
                    "from": {"id": 29, "is_bot": False, "first_name": "Test", "username": "fixture_user"},
                }}]
        elif method == "getChat":
            result = chat | {
                "accepted_gift_types": dict.fromkeys(
                    ("unlimited_gifts", "limited_gifts", "unique_gifts", "premium_subscription", "gifts_from_channels"),
                    False,
                ),
                "max_reaction_count": 1,
                "accent_color_id": 0,
            }
        elif method == "sendMessage":
            params = await request.post()
            assert params["chat_id"] == str(chat["id"])
            text = params["text"]
            if text.startswith("Имя клиента"):
                reports.append(text)
                got_report.set()
            result = {"message_id": 5, "date": 1768694400, "chat": chat, "text": text}
        else:
            raise AssertionError(method)
        return web.json_response({"ok": True, "result": result})

    app = web.Application()
    app.router.add_post("/bot{token}/{method}", api)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = runner.addresses[0][1]
    bot = Bot(token, session=AiohttpSession(api=TelegramAPIServer.from_base(f"http://127.0.0.1:{port}")))

    original_context = BrowserParser.context
    async def fixture_context(parser, name):
        existing = name in parser.contexts
        context = await original_context(parser, name)
        if not existing:
            await context.route("https://t.me/s/example**", lambda route: route.fulfill(
                content_type="text/html; charset=utf-8", body=PREVIEW,
            ))
        return context

    schema = "service_smoke_" + uuid4().hex
    admin = await asyncpg.connect(url)
    try:
        await admin.execute(f"CREATE SCHEMA {schema}")
        settings = Settings(
            token, url, 0.1, ("@fixture_user",), (Source.parse("@example"),),
            None, None, "unused", None, os.getenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE"),
        )
        create_pool = asyncpg.create_pool

        def test_pool(*args, **kwargs):
            return create_pool(*args, **kwargs, server_settings={"search_path": schema})
        with patch("tg_clients_parser.main.Bot", return_value=bot), \
                patch("tg_clients_parser.main.asyncpg.create_pool", new=test_pool), \
                patch.object(BrowserParser, "context", fixture_context):
            service = asyncio.create_task(run(settings))
            outcome = asyncio.create_task(asyncio.wait_for(got_report.wait(), 12))
            try:
                done, _ = await asyncio.wait((service, outcome), return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
                await asyncio.sleep(1.7)
                assert len(reports) == 1
                assert "Нужен\nсайт" in reports[0] and "МСК" in reports[0]
                assert await admin.fetchval(f"SELECT count(*) FROM {schema}.posts") == 1
                assert await admin.fetchval(
                    f"SELECT count(*) FROM {schema}.report_deliveries WHERE delivered_at IS NOT NULL",
                ) == 1
                print("Service started, polled /start, parsed a browser post, and delivered exactly one report in repeated cycles.")
            finally:
                service.cancel()
                outcome.cancel()
                await asyncio.gather(service, outcome, return_exceptions=True)
    finally:
        await admin.execute(f"DROP SCHEMA {schema} CASCADE")
        await admin.close()
        await runner.cleanup()

if __name__ == "__main__":
    asyncio.run(smoke())
