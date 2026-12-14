# TG Clients Parser

A command-line tool for structured collection of Telegram data. It extracts members, messages and invite links from public and private groups and channels, and exports everything to CSV files.

## Features

- Scrape **member lists** from public and private groups to CSV
- Scrape **chat messages** from public and private groups to CSV
- Extract and de-duplicate **t.me invite links** from chat history
- Look up a **Telegram user** by username or (limited) numeric ID
- Identify **sticker pack creator ID** (inferred via sticker set ID)
- Proxy support:
  - Save proxy (`--set-proxy`)
  - Remove proxy (`--remove-proxy`)
  - One-off proxy override (`--proxy`)

## Requirements

- Python 3.10+

## Install

```bash
git clone https://github.com/Advanced-Digital-Agency/tg_clients_parser.git
cd tg_clients_parser
pip install -r requirements.txt
pip install -e .
```

Verify installation:

```bash
tg_clients_parser --help
```

## Output Structure

All collected data is stored in a single runtime folder:

```text
TG Clients Parser Output/
├── members/
│   └── members_<target>_<timestamp>.csv
├── chats/
│   └── messages_<target>_<timestamp>.csv
└── crawled_links/
    └── crawled_links_<target>_<timestamp>.csv
```

## Telegram API Credentials

- Go to **https://my.telegram.org** and log in with your Telegram account.
- Open **API development tools** to generate your **API ID** and **API Hash**, which are required to authenticate the tool with Telegram.

## Basic Usage

Scrape members and chats:

```bash
tg_clients_parser https://t.me/examplegroup --members --chats
```

Extract invite links only:

```bash
tg_clients_parser https://t.me/examplegroup --crawl-invites
```

User lookup:

```bash
tg_clients_parser --user 123456789
tg_clients_parser --user @username
```

Sticker pack creator lookup:

```bash
tg_clients_parser --sticker-pack https://t.me/addstickers/packname
```

## Proxy Support

SOCKS proxies are supported (Tor / VPN-friendly).

One-off proxy:

```bash
tg_clients_parser --proxy socks5://127.0.0.1:9050 <target> --chats
```

Save proxy for future runs:

```bash
tg_clients_parser --set-proxy socks5://127.0.0.1:9050
```

Remove saved proxy:

```bash
tg_clients_parser --remove-proxy
```

## Authentication & Config

On first run, the tool will prompt for:

- Telegram API ID
- Telegram API Hash
- User account or bot token

Credentials are stored locally in:

```text
~/.tg_clients_parser.conf
```

Session files are reused automatically.

## Limitations

- Some groups do not expose member lists
- Private groups require valid invite links
- Sticker creator attribution is not always guaranteed
- Subject to Telegram API limits

## Disclaimer

Users are solely responsible for ensuring that their use of this tool complies with applicable laws and regulations, platform terms of service, and ethical research standards. The authors and contributors assume no liability for misuse of this tool or for any consequences arising from its use.
