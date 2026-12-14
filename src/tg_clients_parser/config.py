from dataclasses import dataclass
import json
import math
import os
import re

from .models import Source


def read_list(name: str) -> list[str]:
    try:
        values = json.loads(os.getenv(name, "[]"))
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
    catalog: str = ""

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

        recipients = tuple(dict.fromkeys(item.lower() for item in read_list("REPORT_FOR")))
        if any(not re.fullmatch(r"@[a-z0-9_]+", item) for item in recipients):
            raise ValueError("REPORT_FOR must contain Telegram @usernames")

        api_id = os.getenv("TG_API_ID")
        api_hash = os.getenv("TG_API_HASH")
        if bool(api_id) != bool(api_hash) or (api_id and (not api_id.isdecimal() or int(api_id) <= 0)):
            raise ValueError("Set TG_API_ID and TG_API_HASH together, with a positive numeric TG_API_ID")

        return cls(
            bot_token, database_url, interval, recipients,
            tuple(dict.fromkeys(Source.parse(item) for item in read_list("SOURCES"))),
            int(api_id) if api_id else None, api_hash,
            os.getenv("TG_SESSION", "tg_clients_parser"),
            os.getenv("TG_WEB_PROFILE"), os.getenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE"),
            tuple(read_list("DISCOVERY_QUERIES")) if "DISCOVERY_QUERIES" in os.environ else (
                "бизнес чат", "предприниматели", "фриланс заказы", "ищу подрядчика",
            ),
            tuple(read_list("DISCOVERY_PAGES")),
            os.getenv("DISCOVERY_CSV", "telegram-communities-2026-12-14.csv"),
        )
