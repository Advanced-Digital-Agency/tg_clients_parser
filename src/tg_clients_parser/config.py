from dataclasses import dataclass, field
import json
import math
import os
from pathlib import Path
import re

from .filters import LeadFilter
from .models import Source


DEFAULT_CONFIG = Path(__file__).with_name("discovery.json")


def read_list(name: str, values) -> list[str]:
    try:
        if isinstance(values, str):
            values = json.loads(values)
    except ValueError as exc:
        raise ValueError(f"{name} must be a JSON array") from exc
    if not isinstance(values, list) or not all(isinstance(item, str) and item.strip() for item in values):
        raise ValueError(f"{name} must be a JSON array of non-empty strings")
    return [item.strip() for item in values]


@dataclass(frozen=True)
class Settings:
    bot_token: str
    database_url: str
    interval_seconds: float
    recipients: tuple[str, ...]
    sources: tuple[Source, ...]
    api_id: int | None
    api_hash: str | None
    session: str
    browser_profile: str | None
    browser_executable: str | None
    queries: tuple[str, ...] = ()
    directories: tuple[str, ...] = ()
    catalog: tuple[dict, ...] = ()
    lead_filter: LeadFilter = field(default_factory=LeadFilter)

    catalog_only: bool = False

    @classmethod
    def from_env(cls) -> "Settings":
        bot_token = os.getenv("TG_BOT_SECRET_KEY")
        database_url = os.getenv("DATABASE_URL")
        if not bot_token or not database_url:
            raise ValueError("Set TG_BOT_SECRET_KEY and DATABASE_URL")

        try:
            interval = float(os.getenv("REPORT_FREQUENCY_HOUR", "1")) * 3600
        except ValueError as exc:
            raise ValueError("REPORT_FREQUENCY_HOUR must be a positive number") from exc
        if not math.isfinite(interval) or interval <= 0:
            raise ValueError("REPORT_FREQUENCY_HOUR must be a positive number")

        recipients = tuple(dict.fromkeys(item.lower() for item in read_list("REPORT_FOR", os.getenv("REPORT_FOR", "[]"))))
        if any(not re.fullmatch(r"@[a-z0-9_]+", item) for item in recipients):
            raise ValueError("REPORT_FOR must contain Telegram @usernames")

        api_id = os.getenv("TG_API_ID")
        api_hash = os.getenv("TG_API_HASH")
        if bool(api_id) != bool(api_hash) or (api_id and (not api_id.isdecimal() or int(api_id) <= 0)):
            raise ValueError("Set TG_API_ID and TG_API_HASH together, with a positive numeric TG_API_ID")

        path = Path(os.getenv("DISCOVERY_CONFIG", DEFAULT_CONFIG))
        try:
            config = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"Cannot read discovery JSON at {path}") from exc
        if not isinstance(config, dict):
            raise ValueError("Discovery configuration must be a JSON object")
        catalog_only = config.get("catalog_only", False)
        if not isinstance(catalog_only, bool):
            raise ValueError("catalog_only must be a boolean")
        catalog = config.get("communities", [])
        if not isinstance(catalog, list) or not all(
            isinstance(item, dict) and isinstance(item.get("url"), str)
            and re.fullmatch(r"https://t[.]me/[A-Za-z0-9_]{1,32}", item["url"])
            for item in catalog
        ):
            raise ValueError("communities must contain public t.me URLs")
        sources = read_list("sources", config.get("sources", []))
        lead_filter = LeadFilter.from_config(config.get("filters"))

        return cls(
            bot_token, database_url, interval, recipients,
            tuple(dict.fromkeys(Source.parse(item) for item in sources)),
            int(api_id) if api_id else None, api_hash,
            os.getenv("TG_SESSION", "tg_clients_parser"),
            os.getenv("TG_WEB_PROFILE"), os.getenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE"),
            tuple(read_list("queries", config.get("queries", []))),
            tuple(read_list("pages", config.get("pages", []))),
            tuple(catalog),
            lead_filter, catalog_only,
        )
