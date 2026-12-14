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
from ..models import Post

LOG = logging.getLogger(__name__)
MOSCOW = ZoneInfo("Europe/Moscow")


class Trigger:
    """Wakes every worker loop when a recipient sends /start."""

    def __init__(self) -> None:
        self._events: list[asyncio.Event] = []

    def channel(self) -> asyncio.Event:
        event = asyncio.Event()
        self._events.append(event)
        return event

    def set(self) -> None:
        for event in self._events:
            event.set()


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
            await database.register(username, message.chat.id)
            if trigger is not None:
                trigger.set()
            await message.answer("Вы подписаны на отчёты. Поиск заказов запущен.")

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
) -> None:
    chat_id = await database.chat_id(username)
    if chat_id is None:
        return

    while True:
        try:
            async with database.claim(username) as (connection, delivery):
                if delivery is None:
                    return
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
        # The Bot API's default per-chat rate is approximately one message per second.
        await asyncio.sleep(1.05)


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
        await asyncio.sleep(1.05)
