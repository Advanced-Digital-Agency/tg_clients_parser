# TG Clients Parser

A Telegram bot that reads configured channels and groups and sends new leads to
a list of Telegram users on a schedule. It stores posts and delivery progress in
PostgreSQL and uses the channel or group ID together with the message ID to
recognize a previously seen post.

## Setup

Install Python 3.10 or later, start PostgreSQL, and create a database and a role
with permission to create tables in its schema. Install the service and its
browser dependencies.

```bash
python -m pip install .
python -m playwright install --with-deps chromium
```

Create a bot through [@BotFather](https://t.me/BotFather). Configure the service
through environment variables.

```bash
export TG_BOT_SECRET_KEY='YOUR_BOT_TOKEN'
export DATABASE_URL='postgresql://parser:password@localhost:5432/parser'
export REPORT_FREQUENCY_HOUR='1'
export REPORT_FOR='["@pavel1711"]'
export SOURCES='["@example_jobs", "https://t.me/example_group", "Exact source title"]'
```

`REPORT_FOR` and `SOURCES` are JSON arrays and default to `[]`.
`REPORT_FREQUENCY_HOUR` defaults to one hour and accepts a positive fractional
value. Each recipient must send `/start` to the bot in a private chat so it
can save their chat ID. The bot checks the current Telegram username before
delivery. If a recipient changes their username, update the allowlist and have
them send `/start` again.

### Telegram history session

Configure a user session to search Telegram and read history directly. Generate
an API ID and hash at [my.telegram.org](https://my.telegram.org), then authorize
a session once from the same directory and as the same user that runs the
service. An existing Telethon user session can also be reused by setting
`TG_SESSION` to its path without the `.session` suffix.

```bash
export TG_API_ID='YOUR_API_ID'
export TG_API_HASH='YOUR_API_HASH'
export TG_SESSION='tg_clients_parser'
python -c 'import os; from telethon.sync import TelegramClient; TelegramClient(os.environ["TG_SESSION"], int(os.environ["TG_API_ID"]), os.environ["TG_API_HASH"]).start().disconnect()'
```

Supported source forms include usernames, `t.me` channel and message links,
invite links, and exact group or channel titles. Use usernames or links to
disambiguate titles. Private sources require an account with access or a valid
invitation. The service uses a configured invite to join through Telethon.

### Browser fallback

When the Telegram history session cannot read a source, Playwright tries its
public web preview and follows the older-history pages. Public previews also
work without a Telegram history session.

For channels or groups with no public preview, set `TG_WEB_PROFILE` to a
dedicated, private Chromium profile. Open Telegram Web K with that profile
once and sign in using an account that has access. Close the setup browser
before starting the service. Run the setup with the same Chromium installation
as the service. If using system Chrome or Chromium, set
`PLAYWRIGHT_CHROMIUM_EXECUTABLE` to its executable in both places.

```bash
export TG_WEB_PROFILE='/path/to/private/telegram-profile'
python - <<'PY'
import os
from playwright.sync_api import sync_playwright

with sync_playwright() as playwright:
    browser = playwright.chromium.launch_persistent_context(
        os.environ["TG_WEB_PROFILE"], headless=False,
        executable_path=os.getenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE"),
    )
    browser.pages[0].goto("https://web.telegram.org/k/")
    input("Sign in, join the configured private sources, then press Enter: ")
    browser.close()
PY
```

### Run

```bash
tg_clients_parser
```

The service scans on startup and on the configured interval. On its first
successful scan it walks the accessible history. Later scans stop at the
previously checked position. It reports text posts and media captions, using
the author or channel name for the client and the message text for the task.

Each report includes the client name, publication date and time in Moscow
(`Europe/Moscow`), task text, and original post link when available. It sends
reports only to the configured recipients. A failed delivery stays pending for
the next cycle, independently of other recipients. Already delivered parts are
recorded in PostgreSQL. If the process loses its connection after Telegram
accepts a send and before PostgreSQL records it, the pending part may be retried.

## Tests

```bash
python -m unittest discover -s tests -v
```

Set `TEST_DATABASE_URL` to run the PostgreSQL integration checks. They use a
temporary schema. Set `TEST_CHROMIUM_EXECUTABLE` to a Chrome or Chromium binary
to run the Playwright integration checks, including with a system browser.

Run `python experiments/preview_smoke.py` to check two pages from Telegram's
public announcements channel in a real browser.
With `TEST_DATABASE_URL` set, run `python experiments/service_smoke.py` to
exercise the full service against a local Bot API fixture.

## Документация

- [Конфигурация на русском](docs/ru/configuration.md)

## Automatic discovery

The agent runs with an empty `SOURCES` list. At startup it imports the repository
CSV (also copied into the Docker image), configured sources and sources and links
from stored posts. An authorized Telethon session adds public dialogs and global
search results. The browser reads configured public directories independently.
Both readers follow public Telegram links in posts, including embedded links.
Invites in discovered content are ignored. Only configure private sources you
intend the account to access.

| Setting | Default and behavior |
| --- | --- |
| `DISCOVERY_CSV` | `telegram-communities-2026-12-14.csv` in the working directory. Set an absolute path for other installations, or an empty string to skip. |
| `DISCOVERY_QUERIES` | JSON array defaulting to `["бизнес чат","предприниматели","фриланс заказы","ищу подрядчика"]`. |
| `DISCOVERY_PAGES` | JSON array of HTTPS pages, default `[]`. A literal `{query}` expands once per URL-encoded search term. Pages must expose links or text without JavaScript. |

PostgreSQL retains sources across restarts and configuration changes. To load
additional public communities directly, use canonical lowercase handles, e.g.
`INSERT INTO communities (source) VALUES ('@example') ON CONFLICT DO NOTHING;`.
The worker takes the oldest 50 due entries at a time. Each becomes eligible
again after `REPORT_FREQUENCY_HOUR`, even on failure. Large catalogs take
longer to cycle. A new automatic reader starts with up to 30 recent messages
per source and then reads to its checkpoint. Configured sources retain full
history scanning. **Each new text post still queues a separate notification**,
so importing a large catalog can create a large delivery queue.

The bot sends each registered recipient a separate summary after Moscow
midnight for the previous calendar day, including empty days. It lists newly
recorded communities, including initial imports. Untyped catalog entries and
links need confirmation first. A group membership count can confirm a public
group even when history is inaccessible (`reader = 'landing'`). Pending daily
parts resume after failures or restarts. Telegram access, search coverage and
page visibility limit what the agent can discover and read.
