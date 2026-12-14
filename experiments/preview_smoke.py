"""Verify pagination and identity against a public Telegram preview."""

import asyncio
from contextlib import AsyncExitStack, aclosing
import os

from tg_clients_parser.models import Source
from tg_clients_parser.playwrite.parser import BrowserParser

async def main():
    async with AsyncExitStack() as stack:
        browser = BrowserParser(stack, None, os.getenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE"))
        async with aclosing(browser.posts(Source.parse("@telegram"), "preview")) as posts:
            ids = []
            for _ in range(25):
                post = await anext(posts)
                assert post.peer_id == -1001005640892
                assert post.source.startswith("https://t.me/telegram/")
                ids.append(post.message_id)
            assert ids == sorted(set(ids), reverse=True)
            print(f"Live public channel: extracted {len(ids)} unique posts across two pages ({ids[0]} to {ids[-1]})")

if __name__ == "__main__":
    asyncio.run(main())
