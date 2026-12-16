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
```

`REPORT_FOR` is a JSON array and defaults to `[]`.
`REPORT_FREQUENCY_HOUR` defaults to one hour and accepts a positive fractional
value. The first `/start` from a recipient only subscribes them (saves their
chat ID). A later `/start` from the same recipient forces an immediate scan
and delivers that recipient's queued reports only — other recipients are not
disturbed until the next scheduled pass. The bot checks the current Telegram
username before delivery. If a recipient changes their username, update the
allowlist and have them send `/start` again. Deliveries pause for two seconds
between messages and between recipients so the Bot API and the server are not
flooded.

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

### Relevance filter

Every candidate post is checked before it is saved and again before a queued
report is delivered. A post is reported only when it contains both:

- a service from Ada's scope: landing pages, business and corporate websites,
  online stores, AI and automation, bots, integrations, parsers, redesign and
  related web work;
- a clear demand signal such as `нужен`, `ищу`, `требуется`, `кто может` or
  `looking for`.

A budget/price (`бюджет`, `стоимость`, `$`…) or a ready spec (`техзадание`,
`тз есть`, `бриф`) counts as a concreteness signal in the result, but is
**not** required by default: many clients do not know the price yet and specs
are subjective. Set `"require_budget": true` in the filters to additionally
demand one of them. Guides talking *about* a service are dropped by the stop
list (editorial markers, library/docs links), the length cap and the missing
demand signal.

Posts with stop terms are dropped: vacancies and resumes, tutorials and
courses, GitHub/awesome link dumps, promo spam, competitor service offers,
analytical or news articles and similar noise. The default lists live in
[`filters.json`](src/tg_clients_parser/filters.json).

To customize them, add a `filters` object to the discovery JSON selected by
`DISCOVERY_CONFIG`. A specified list replaces the corresponding default list;
omitted keys keep their defaults.

```json
{
  "filters": {
    "services": ["сайт", "лендинг", "интернет-магазин", "автоматизация"],
    "intent": ["нужен", "ищу", "требуется", "кто может"],
    "budget": ["бюджет", "стоимость", "$"],
    "spec": ["техзадание", "тз есть", "бриф"],
    "exclude": ["вакансия", "курс по", "github.com"],
    "providers": ["оказываю услуги"],
    "min_score": 2,
    "require_intent": true,
    "require_budget": false
  }
}
```

## Deployment (GitHub Actions)

[`.github/workflows/deploy.yml`](.github/workflows/deploy.yml) runs the tests
on every push and pull request. On `main` it additionally builds the Docker
image, pushes it to GHCR as
`ghcr.io/advanced-digital-agency/tg_clients_parser:sha-<commit>` (plus
`:latest`), copies `docker-compose.yml` to the server and restarts the app
with that exact image (`docker compose pull` + `up -d`). Rollback is just
redeploying the previous sha tag.

One-time setup:

- Repository **variables**: `SERVER_HOST`, `SERVER_USER`, `SERVER_PATH`
  (directory holding `docker-compose.yml` and `.env`), and optionally
  `SERVER_PORT` (defaults to 22). The workflow also accepts them as secrets.
- Repository **secret**: `SERVER_PASSWORD` — the server user's SSH password
  (the deploy logs in with `sshpass`; the value is masked in logs). Keep it a
  secret, never a variable.
- On the server: Docker with the Compose plugin, a `.env` next to the
  compose file, and — while the GHCR package is private — a one-time
  `docker login ghcr.io` with a token that has `read:packages`.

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

The wheel and Docker image include [discovery.json](src/tg_clients_parser/discovery.json).
The default catalog uses six project feeds and exchanges selected from the
repository CSV by title and description. With `catalog_only: true`, automatic
scans only visit these communities, even on databases with older sources.
Pending reports outside the current public list are skipped and marked complete.
This queue check applies when all explicit sources are @handles or public links
(or none are set). Invites and titles cannot reliably be mapped to post links,
so configurations using them retain text-only filtering for pending reports.
Explicit `sources` still run separately. No historical records are deleted.
Omit this flag or set it to false to enable open discovery as described below.
The [regional research](docs/ru/research.md) documents the previous catalog.

To customize discovery, set `DISCOVERY_CONFIG` to a local JSON file replacing
the packaged one. Move any previous manually configured sources to `sources`
in that file. Keep private invitations out of version control.

```json
{
  "sources": [],
  "queries": ["бизнес чат Беларусь", "предприниматели Москва"],
  "pages": ["https://t.me/businessbelarus"],
  "communities": [
    {"url": "https://t.me/biznes_spb", "country": "RU", "type": "supergroup"}
  ]
}
```

At startup the agent imports the catalog and sources and links from stored
posts. An authorized Telethon session adds public dialogs and global search
results for `queries`. The browser reads HTTPS `pages` independently. A literal
`{query}` expands once per URL-encoded search term. Pages must expose links or
text without JavaScript. Both readers follow public Telegram links in posts,
including embedded links. Invites in discovered content are ignored.

PostgreSQL retains sources across restarts and configuration changes. To load
additional public communities directly, use canonical lowercase handles, e.g.
`INSERT INTO communities (source) VALUES ('@example') ON CONFLICT DO NOTHING;`.
The worker takes the oldest 50 due entries at a time. Each becomes eligible
again after `REPORT_FREQUENCY_HOUR`, even on failure. Large catalogs take
longer to cycle. A new automatic reader starts with up to 30 recent messages
per source and then reads to its checkpoint. Configured sources retain full
history scanning. **Each new text post still queues a separate notification**,
so importing a large catalog can create a large delivery queue.

The bot sends each registered recipient a separate summary at 17:00 Moscow
time for the previous calendar day, including empty days. It lists newly
recorded communities, including initial imports. Untyped catalog entries and
links need confirmation first. A group membership count can confirm a public
group even when history is inaccessible (`reader = 'landing'`). Pending daily
parts resume after failures or restarts. Telegram access, search coverage and
page visibility limit what the agent can discover and read.
