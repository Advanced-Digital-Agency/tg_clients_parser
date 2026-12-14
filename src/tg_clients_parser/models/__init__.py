from dataclasses import dataclass
from datetime import datetime
import re
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Source:
    value: str
    username: str | None = None
    invite: str | None = None
    channel_id: int | None = None

    @classmethod
    def parse(cls, value: str) -> "Source":
        if value.lower().startswith(("https://", "http://", "t.me/")):
            url = urlsplit(value if "://" in value else "https://" + value)
            if url.netloc.lower() != "t.me":
                raise ValueError("SOURCES links must use t.me")
            parts = url.path.strip("/").split("/")
            if parts[0].startswith("+") or parts[0] == "joinchat":
                invite = parts[0][1:] if parts[0].startswith("+") else next(iter(parts[1:]), "")
                if not re.fullmatch(r"[A-Za-z0-9_-]+", invite):
                    raise ValueError("Invalid Telegram invite link in SOURCES")
                return cls("https://t.me/+" + invite, invite=invite)
            if parts[0] == "c" and len(parts) >= 2 and parts[1].isdigit():
                channel_id = int(parts[1])
                return cls(f"https://t.me/c/{channel_id}", channel_id=channel_id)
            username = (parts[1] if parts[0] == "s" and len(parts) > 1 else parts[0]).lower()
            if not re.fullmatch(r"[a-z0-9_]+", username):
                raise ValueError("Invalid Telegram channel link in SOURCES")
            return cls("@" + username, username=username)
        if re.fullmatch(r"@?[A-Za-z0-9_]+", value):
            username = value.lstrip("@").lower()
            # Preserve a bare name for exact-title resolution if username lookup fails.
            return cls(value if not value.startswith("@") else "@" + username, username=username)
        return cls(value)

    @property
    def label(self) -> str:
        return "private invite" if self.invite else self.value


@dataclass(frozen=True)
class Post:
    peer_id: int
    message_id: int
    published_at: datetime
    client_name: str
    task: str
    source: str
    links: tuple[str, ...] = ()


class SourceUnavailable(Exception):
    """The reader could not finish reading the requested Telegram source."""
