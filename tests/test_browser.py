import base64
from contextlib import AsyncExitStack, aclosing
from datetime import datetime, timezone
import json
import os
import unittest
from urllib.parse import urlsplit

from playwright.async_api import async_playwright

from tg_clients_parser.models import Post, Source
from tg_clients_parser.playwrite.parser import BrowserParser


def preview(*ids: int, older: int | None = None) -> str:
    html = f'<link rel="prev" href="/s/example?before={older}">' if older else ""
    html += '<section class="tgme_channel_history">'
    for mid in ids:
        token = base64.urlsafe_b64encode(json.dumps({"c": -456, "p": mid}).encode()).decode().rstrip("=")
        html += f"""
        <div class="tgme_widget_message" data-post="example/{mid}" data-view="{token}">
          <span class="tgme_widget_message_owner_name">Example</span>
          <span class="tgme_widget_message_signature">Клиент</span>
          <div class="tgme_widget_message_text">Нужен<br>сайт</div>
          <a class="tgme_widget_message_date" href="https://t.me/example/{mid}">
            <time datetime="2026-01-02T22:30:00+00:00"></time>
          </a>
        </div>"""
    return html + """</section><script>
        document.querySelectorAll('.tgme_widget_message').forEach(node => delete node.dataset.view);
    </script>"""


@unittest.skipUnless(os.getenv("TEST_CHROMIUM_EXECUTABLE"), "set TEST_CHROMIUM_EXECUTABLE for browser integration checks")
class BrowserTests(unittest.IsolatedAsyncioTestCase):
    async def test_preview_reads_pages_and_uses_same_post_identity_as_telegram(self):
        async with AsyncExitStack() as resources:
            parser = BrowserParser(resources, None, os.environ["TEST_CHROMIUM_EXECUTABLE"])
            context = await parser.context("preview")
            async def handle(route):
                query = urlsplit(route.request.url).query
                await route.fulfill(
                    content_type="text/html; charset=utf-8",
                    body=preview(7, 8, 9) if query else preview(9, 10, older=9),
                )
            await context.route("https://t.me/s/example**", handle)
            posts = [post async for post in parser.posts(Source.parse("@example"), "preview")]
        self.assertEqual([post.message_id for post in posts], [10, 9, 8, 7])
        self.assertTrue(all(post.peer_id == -1000000000456 for post in posts))
        self.assertEqual(posts[0], Post(
            -1000000000456, 10, datetime(2026, 1, 2, 22, 30, tzinfo=timezone.utc),
            "Клиент", "Нужен\nсайт", "https://t.me/example/10",
        ))

    async def test_web_reads_private_channel_message_and_server_id(self):
        async with AsyncExitStack() as resources:
            parser = BrowserParser(resources, None, os.environ["TEST_CHROMIUM_EXECUTABLE"])
            playwright = await resources.enter_async_context(async_playwright())
            browser = await playwright.chromium.launch(executable_path=parser.executable)
            resources.push_async_callback(browser.close)
            context = await browser.new_context()
            resources.push_async_callback(context.close)
            await context.route("https://web.telegram.org/k/**", lambda route: route.fulfill(
                content_type="text/html; charset=utf-8",
                body="""
                    <div class="chat-info"><span class="peer-title">Private source</span></div>
                    <div class="bubbles scrolled-down">
                    <div class="scrollable" style="height: 80px; overflow-y: scroll">
                      <div class="bubble" style="height: 160px" data-peer-id="-456" data-mid="4294967306" data-timestamp="1767393000">
                        <span class="name">Клиент</span>
                        <div class="message">Нужен<br>сайт<span class="time">22:30</span></div>
                      </div>
                    </div></div>
                    <script>
                    const scroll = document.querySelector('.scrollable');
                    scroll.scrollTop = scroll.scrollHeight;
                    scroll.addEventListener('scroll', () => {
                        if (scroll.scrollTop !== 0 || scroll.children.length > 1) return;
                        scroll.insertAdjacentHTML('afterbegin',
                            '<div class="bubble" data-peer-id="-456" data-mid="4294967305" ' +
                            'data-timestamp="1767392999"><div class="message">Earlier post</div></div>');
                    });
                    </script>
                """,
            ))
            page = await context.new_page()
            async with aclosing(parser.web_posts(page, Source.parse("https://t.me/c/456/10"))) as posts:
                post = await anext(posts)
                self.assertEqual(post.peer_id, -1000000000456)
                self.assertEqual(post.message_id, 10)
                self.assertEqual(post.client_name, "Клиент")
                self.assertEqual(post.task, "Нужен\nсайт")
                self.assertEqual(post.source, "https://t.me/c/456/10")
                older = await anext(posts)
                self.assertEqual((older.message_id, older.task), (9, "Earlier post"))

    async def test_directory_discovery_and_public_group_without_history(self):
        from unittest.mock import AsyncMock
        from tg_clients_parser.config import Settings
        from tg_clients_parser.discovery import discover
        from tg_clients_parser.main import collect_source
        from tg_clients_parser.tg.parser import TelegramParser

        async with AsyncExitStack() as resources:
            browser = BrowserParser(resources, None, os.environ["TEST_CHROMIUM_EXECUTABLE"])
            context = await browser.context("preview")
            async def handle(route):
                body = (
                    '<a href="https://t.me/GroupChat">Group</a> t.me/+private'
                    if "directory.test" in route.request.url
                    else '<div class="tgme_page_extra">123 members</div>'
                )
                await route.fulfill(content_type="text/html", body=body)

            await context.route("**/*", handle)
            database = AsyncMock()
            settings = Settings("1:dummy", "unused", 3600, (), (), None, None, "unused", None, None,
                                directories=("https://directory.test/",))
            telegram = TelegramParser(None)
            await discover(database, settings, telegram, browser)
            database.communities.add.assert_awaited_once_with({"@groupchat"}, "directory", False)
            reader = await collect_source(database, Source.parse("@groupchat"), (), telegram, browser, True)
            self.assertEqual(reader, "landing")
            database.save.assert_not_awaited()
