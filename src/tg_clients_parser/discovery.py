"""Find public communities without joining invites encountered in untrusted content."""

import csv
import logging
from pathlib import Path
import re
from urllib.parse import quote_plus

from telethon import errors, functions, types
from playwright.async_api import Error

from .config import Settings
from .db import Database
from .models import Source
from .playwrite.parser import BrowserParser
from .tg.parser import TelegramParser

LOG = logging.getLogger(__name__)
PUBLIC = re.compile(
    r"(?<![\w./@-])(?:https?://)?(?:t\.me|telegram\.me)/(?:s/)?([a-z][a-z0-9_]{0,31})(?![\w-])",
    re.I,
)


def links(text: str) -> set[str]:
    return {
        "@" + name.lower() for name in PUBLIC.findall(text)
        if name.lower() not in {"c", "s", "joinchat", "share", "proxy", "socks", "addstickers", "addemoji", "login"}
    }


async def seed(database: Database, settings: Settings):
    await database.communities.add([s.value for s in settings.sources], "configured")
    # Older installs have links in posts but no community registry.
    existing = set()
    candidates = set()
    async with database.pool.acquire() as conn, conn.transaction():
        async for row in conn.cursor("SELECT source, task FROM posts", prefetch=200):
            value = row["source"]
            if value:
                try:
                    source = Source.parse(value)
                    if not source.invite:
                        existing.add(source.value)
                except ValueError:
                    pass
            candidates.update(links(row["task"]))
    await database.communities.add(existing, "posts")
    await database.communities.add(candidates, "post", False)
    candidates.clear()
    if settings.catalog:
        try:
            with Path(settings.catalog).open(encoding="utf-8-sig", newline="") as file:
                known = set()
                for row in csv.DictReader(file, delimiter=";"):
                    names = links(row.get("Ссылка") or "t.me/" + (row.get("Username") or ""))
                    if row.get("Тип") in {"channel", "group", "supergroup"}:
                        known.update(names)
                    else:
                        candidates.update(names)
                await database.communities.add(known, "catalog")
                await database.communities.add(candidates, "catalog", False)
        except (OSError, UnicodeError, csv.Error) as exc:
            LOG.warning("Cannot read discovery catalog (%s)", type(exc).__name__)


async def discover(database: Database, settings: Settings, telegram: TelegramParser, browser: BrowserParser):
    client = telegram.client
    if client:
        for query in (None, *settings.queries):
            try:
                if not client.is_connected():
                    await client.connect()
                if not await client.is_user_authorized():
                    break
                if query is None:
                    chats = [dialog.entity async for dialog in client.iter_dialogs()]
                else:
                    chats = (await client(functions.contacts.SearchRequest(q=query, limit=100))).chats
                await database.communities.add({
                    "@" + chat.username.lower() for chat in chats
                    if isinstance(chat, types.Channel) and chat.username
                }, "search" if query else "dialogs")
            except (errors.RPCError, ValueError, OSError) as exc:
                LOG.warning("Telegram discovery failed (%s)", type(exc).__name__)
                if isinstance(exc, errors.FloodWaitError):
                    break
    pages = {
        template.replace("{query}", quote_plus(query))
        for template in settings.directories
        for query in (settings.queries if "{query}" in template else ("",))
    }
    for url in sorted(pages):
        if not url.startswith("https://"):
            continue
        try:
            context = await browser.context("preview")
            page = await context.new_page()
            try:
                response = await page.goto(url, wait_until="domcontentloaded")
                if response and response.ok:
                    content = await page.locator("body").evaluate(
                        "body => body.innerText + '\\n' + Array.from(document.links, a => a.href).join('\\n')"
                    )
                    await database.communities.add(links(content), "directory", False)
            finally:
                await page.close()
        except Error as exc:
            LOG.warning("Directory unavailable (%s)", type(exc).__name__)
