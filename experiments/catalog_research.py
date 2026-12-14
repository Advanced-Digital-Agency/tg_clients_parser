"""Inspect a finite list of public organization/Telegram pages, without a session."""
from html import unescape
import re
import sys
from urllib.request import urlopen


for key in sys.argv[1:]:
    url = key if key.startswith("https://") else "https://t.me/" + key
    try:
        with urlopen(url) as response:
            html = unescape(response.read(2_000_000).decode("utf8", "replace"))
    except OSError:
        continue
    info = re.findall(r'(?:property="og:title" content="|class="tgme_page_extra">)([^"<]+)', html)
    links = sorted(set(re.findall(r'https://t.me/([a-zA-Z0-9_]{4,32})', html)))
    if info or links:
        print(key, *info, *links[:25], flush=True)
