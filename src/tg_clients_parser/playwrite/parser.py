import asyncio
import base64
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, aclosing
from datetime import datetime, timezone
import json
from urllib.parse import quote, urljoin, urlsplit

from playwright.async_api import BrowserContext, Error, Page, Playwright, TimeoutError, async_playwright

from ..models import Post, Source, SourceUnavailable

WEB_URL = "https://web.telegram.org/k/"
WEB_MESSAGE_ID_OFFSET = 2**32


class BrowserParser:
    def __init__(self, resources: AsyncExitStack, profile: str | None, executable: str | None):
        self.resources = resources
        self.profile = profile
        self.executable = executable
        self.playwright: Playwright | None = None
        self.context_lock = asyncio.Lock()
        self.contexts: dict[str, BrowserContext] = {}

    async def context(self, reader: str) -> BrowserContext:
        async with self.context_lock:
            return await self._context(reader)

    async def _context(self, reader: str) -> BrowserContext:
        if reader in self.contexts:
            return self.contexts[reader]

        if self.playwright is None:
            self.playwright = await self.resources.enter_async_context(async_playwright())
        playwright = self.playwright
        if reader == "web":
            context = await playwright.chromium.launch_persistent_context(
                self.profile, executable_path=self.executable,
            )
        else:
            browser = await playwright.chromium.launch(executable_path=self.executable)
            self.resources.push_async_callback(browser.close)
            # Server-rendered history has all the metadata. The preview script removes
            # view tokens from the DOM as the posts become visible.
            context = await browser.new_context(java_script_enabled=False)
        self.resources.push_async_callback(context.close)
        self.contexts[reader] = context
        context.once("close", lambda _: self.contexts.pop(reader, None))
        return context

    async def posts(self, source: Source, reader: str) -> AsyncIterator[Post]:
        if (reader == "preview" and not source.username) or (reader == "web" and not self.profile):
            raise SourceUnavailable("This browser reader is unconfigured for the source")

        try:
            context = await self.context(reader)
            page = await context.new_page()
            try:
                iterator = self.preview_posts(page, source) if reader == "preview" else self.web_posts(page, source)
                async with aclosing(iterator):
                    async for post in iterator:
                        yield post
            finally:
                await page.close()
        except (Error, ValueError, KeyError) as exc:
            raise SourceUnavailable(type(exc).__name__) from exc

    async def preview_posts(self, page: Page, source: Source) -> AsyncIterator[Post]:
        url = f"https://t.me/s/{source.username}"
        previous_id = float("inf")
        seen_pages = set()
        while url:
            if url in seen_pages:
                raise SourceUnavailable("Telegram preview repeated a history page")
            seen_pages.add(url)
            response = await page.goto(url, wait_until="domcontentloaded")
            if response is None or not response.ok or urlsplit(page.url).hostname != "t.me":
                raise SourceUnavailable("Telegram preview is unavailable")
            history = page.locator(".tgme_channel_history")
            if not await history.count():
                raise SourceUnavailable("The source has no public channel preview")

            rows = await history.locator(".tgme_widget_message[data-post]").evaluate_all("""nodes =>
                nodes.map(node => {
                    const date = node.querySelector('.tgme_widget_message_date');
                    return {
                        id: Number(node.dataset.post.split('/').pop()),
                        view: node.dataset.view,
                        date: date?.querySelector('time')?.dateTime,
                        link: date?.href,
                        author: (node.querySelector('.tgme_widget_message_signature') ||
                            node.querySelector('.tgme_widget_message_owner_name'))?.innerText,
                        links: Array.from(node.querySelectorAll(".tgme_widget_message_text a"), a => a.href),
                        task: node.querySelector('.tgme_widget_message_text')?.innerText
                    };
                })
            """)
            for row in sorted(rows, key=lambda row: row["id"], reverse=True):
                if row["id"] >= previous_id:
                    continue
                view = row.get("view")
                if not view or not row.get("date") or not row.get("link"):
                    raise SourceUnavailable("The preview omitted post metadata")
                # The view token contains the negative channel ID and server post ID.
                metadata = json.loads(base64.urlsafe_b64decode(view + "=" * (-len(view) % 4)))
                peer_id = int(metadata["c"])
                if peer_id >= 0 or int(metadata["p"]) != row["id"]:
                    raise SourceUnavailable("The preview returned inconsistent post metadata")
                previous_id = row["id"]
                yield Post(
                    peer_id - 10**12, previous_id, datetime.fromisoformat(row["date"].replace("Z", "+00:00")),
                    row.get("author") or source.value, (row.get("task") or "").strip(), row["link"],
                    tuple(row.get("links", [])),
                )

            older = page.locator("link[rel=prev]")
            if not await older.count():
                return
            # The public preview's older-history link is what scrolling up requests.
            href = await older.get_attribute("href")
            next_url = urljoin(page.url, href or "")
            if urlsplit(next_url).hostname != "t.me":
                raise SourceUnavailable("Telegram preview did not advance to older history")
            url = next_url

    async def web_posts(self, page: Page, source: Source) -> AsyncIterator[Post]:
        route = ""
        if source.invite:
            route = "#?tgaddr=" + quote(source.value, safe="")
        elif source.channel_id:
            route = f"#-{source.channel_id}"
        elif source.value.startswith("@"):
            route = "#" + source.value

        await page.goto(WEB_URL + route, wait_until="domcontentloaded")
        if not route:
            search = page.locator("#column-left .input-search-input:visible").first
            await search.fill(source.value)
            match = page.locator("#search-container [data-peer-id^='-']").filter(
                has=page.get_by_text(source.value, exact=True),
            )
            # Playwright's strict click also rejects ambiguous exact titles.
            await match.click()

        bubbles = page.locator(".bubbles:visible").last
        scroll = bubbles.locator(".scrollable").first
        messages = scroll.locator(".bubble[data-mid][data-peer-id]:not(.is-ephemeral)")
        empty = scroll.locator(".placeholder-when-no-messages")
        await messages.first.or_(empty).first.wait_for()
        title = await page.locator(".chat-info:visible .peer-title").first.inner_text()
        # A previously opened conversation can initially land near its unread marker.
        # Move to the latest history before beginning the backwards walk.
        down = page.locator(".chat.is-go-down-visible .bubbles-go-down:visible").last
        if await down.count():
            await down.click()
            await down.wait_for(state="hidden")
        await page.locator(".bubbles.scrolled-down:visible").last.wait_for()

        previous_id = float("inf")
        while True:
            rows = await messages.evaluate_all("""nodes => nodes.map(node => {
                const message = node.querySelector('.message')?.cloneNode(true);
                message?.querySelectorAll('.time, .reply, .reactions, .webpage, .name').forEach(el => el.remove());
                message?.querySelectorAll('br').forEach(el => el.replaceWith('\\n'));
                return {
                    mid: Number(node.dataset.mid),
                    id: Number(node.dataset.textMid || node.dataset.mid),
                    peer: Number(node.dataset.peerId),
                    date: Number(node.dataset.timestamp),
                    author: node.querySelector('.name:not(.forwarded-name)')?.innerText,
                    links: Array.from(message?.querySelectorAll("a") || [], a => a.href),
                    task: message?.textContent
                };
            })""")
            oldest_mid = min((row["mid"] for row in rows if row["mid"] > 0), default=0)
            for row in sorted(rows, key=lambda row: row["id"], reverse=True):
                if not row["date"] or not row["peer"] < 0 or row["id"] <= 0 or row["id"] % 1:
                    continue
                message_id = int(row["id"]) % WEB_MESSAGE_ID_OFFSET
                if not message_id or message_id >= previous_id:
                    continue
                previous_id = message_id
                # Web K represents both channels and basic groups as negative chat IDs.
                channel = row["id"] >= WEB_MESSAGE_ID_OFFSET
                peer_id = row["peer"] - 10**12 if channel else row["peer"]
                link = (
                    f"https://t.me/{source.username}/{message_id}" if source.username and source.value.startswith("@")
                    else f"https://t.me/c/{-row['peer']}/{message_id}" if channel else title
                )
                yield Post(
                    peer_id, message_id, datetime.fromtimestamp(row["date"], timezone.utc),
                    row.get("author") or title, (row.get("task") or "").strip(), link,
                    tuple(row.get("links", [])),
                )

            if not oldest_mid:
                return
            await scroll.evaluate("el => el.scrollTo(0, 0)")
            try:
                await page.wait_for_function(
                    """oldest => [...document.querySelectorAll('.bubbles .bubble[data-mid]')].some(
                        node => node.offsetParent && Number(node.dataset.mid) > 0 &&
                            Number(node.dataset.mid) < oldest && !node.classList.contains('is-ephemeral'))""",
                    arg=oldest_mid, timeout=5000,
                )
            except TimeoutError:
                if await scroll.evaluate("el => el.scrollTop > 1") or await page.locator(".is-connecting:visible").count():
                    raise SourceUnavailable("Telegram Web did not finish loading older history")
                return

    async def public_community(self, source: Source) -> bool:
        """Groups may advertise membership even when history is unavailable."""
        try:
            page = await (await self.context("preview")).new_page()
            try:
                response = await page.goto(f"https://t.me/{source.username}", wait_until="domcontentloaded")
                if not response or not response.ok or urlsplit(page.url).hostname != "t.me":
                    return False
                extra = await page.locator(".tgme_page_extra").all_inner_texts()
                return any(word in text.lower() for text in extra for word in (" members", " subscribers"))
            finally:
                await page.close()
        except Error:
            return False
