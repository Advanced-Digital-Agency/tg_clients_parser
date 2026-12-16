import asyncio
import logging
from zoneinfo import ZoneInfo

from aiogram import Bot, Dispatcher, F
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import CommandStart
from aiogram.types import LinkPreviewOptions, Message

from ..db import Database, Delivery
from ..filters import LeadFilter
from ..models import Post, Source

LOG = logging.getLogger(__name__)
MOSCOW = ZoneInfo("Europe/Moscow")


DELIVERY_PAUSE = 2.0


class Trigger:
    """Wakeups for the worker loops.

    ``channel()`` events wake on any recipient's /start (rescan). The report
    worker uses ``report_channel()``: it wakes too, but ``take_targets()``
    tells it *which* recipients asked, so a personal /start delivers only to
    them instead of everyone. ``set()`` without a username means "everyone".
    """

    def __init__(self) -> None:
        self._channels: list[asyncio.Event] = []
        self._report_channels: list[asyncio.Event] = []
        self._pending: set[str] = set()
        self._everyone = False

    def channel(self) -> asyncio.Event:
        event = asyncio.Event()
        self._channels.append(event)
        return event

    def report_channel(self) -> asyncio.Event:
        event = asyncio.Event()
        self._report_channels.append(event)
        return event

    def set(self, username: str | None = None) -> None:
        if username is None:
            self._everyone = True
        else:
            self._pending.add(username.lower())
        for event in [*self._channels, *self._report_channels]:
            event.set()

    def set_all(self) -> None:
        self.set()

    def take_targets(self) -> tuple[str, ...] | None:
        """Recipients pending a personal delivery, or None for everyone."""
        if self._everyone:
            self._everyone = False
            self._pending.clear()
            return None
        targets = tuple(sorted(self._pending))
        self._pending.clear()
        return targets


def create_dispatcher(
    database: Database, recipients: tuple[str, ...], trigger: Trigger | None = None,
) -> Dispatcher:
    dispatcher = Dispatcher()

    @dispatcher.message(CommandStart(), F.chat.type == ChatType.PRIVATE)
    async def register(message: Message) -> None:
        user = message.from_user
        if not user or not user.username:
            return
        username = "@" + user.username.lower()
        if username in recipients:
            is_new = await database.chat_id(username) is None
            await database.register(username, message.chat.id)
            if is_new:
                await message.answer("Вы подписаны на отчёты. Результаты поиска придут автоматически.")
            else:
                await message.answer("Запускаю поиск для вас.")
                if trigger is not None:
                    trigger.set(username)

    return dispatcher


def report_parts(post: Post) -> list[str]:
    published = post.published_at.astimezone(MOSCOW).strftime("%d.%m.%Y %H:%M:%S")
    report = (
        f"Имя клиента - {post.client_name}\n"
        f"Дата и время публикации - {published} (МСК)\n"
        f"Задача - {post.task}\n"
        f"Источник - {post.source}"
    )
    parts = []
    start = length = 0
    for index, character in enumerate(report):
        units = 2 if ord(character) > 0xFFFF else 1
        if length + units > 4096:
            parts.append(report[start:index])
            start, length = index, 0
        length += units
    parts.append(report[start:])
    return parts


async def deliver_recipient(
    bot: Bot, database: Database, username: str, lead_filter: LeadFilter | None = None,
    allowed_usernames: set[str] | None = None,
) -> None:
    chat_id = await database.chat_id(username)
    if chat_id is None:
        return

    while True:
        try:
            async with database.claim(username) as (connection, delivery):
                if delivery is None:
                    return
                if allowed_usernames is not None and Source.parse(delivery.post.source).username not in allowed_usernames:
                    LOG.debug("Skipping queued post outside the active catalog, peer=%s", delivery.post.peer_id)
                    await database.delivered(connection, username, delivery, complete=True)
                    continue
                if lead_filter is not None and not lead_filter.match(delivery.post.task):
                    # Posts queued before the filter was enabled must not reach recipients.
                    await database.delivered(connection, username, delivery, complete=True)
                    continue
                chat = await bot.get_chat(chat_id)
                if chat.type != ChatType.PRIVATE or not chat.username or "@" + chat.username.lower() != username:
                    LOG.warning("Recipient %s needs to register again with /start", username)
                    return
                parts = report_parts(delivery.post)
                index = delivery.next_part
                await bot.send_message(
                    chat_id, parts[index], link_preview_options=LinkPreviewOptions(is_disabled=True),
                )
                await database.delivered(connection, username, delivery, complete=index == len(parts) - 1)
        except TelegramAPIError as exc:
            LOG.warning("Delivery to %s will be retried after %s", username, type(exc).__name__)
            return
        # One message per second per chat is the Bot API limit; 2 s tolerates clocks and jitter.
        await asyncio.sleep(DELIVERY_PAUSE)


async def deliver_daily(bot: Bot, database: Database, username: str, today) -> None:
    await database.communities.start_day(username, today)
    chat_id = await database.chat_id(username)
    if chat_id is None:
        return

    async def send(text: str):
        chat = await bot.get_chat(chat_id)
        if chat.type != ChatType.PRIVATE or not chat.username or "@" + chat.username.lower() != username:
            raise ValueError("Recipient needs to register again with /start")
        await bot.send_message(chat_id, text, link_preview_options=LinkPreviewOptions(is_disabled=True))

    while await database.communities.daily_part(username, today, send):
        await asyncio.sleep(DELIVERY_PAUSE)
