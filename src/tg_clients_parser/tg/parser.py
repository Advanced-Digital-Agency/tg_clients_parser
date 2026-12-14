from collections.abc import AsyncIterator

from telethon import TelegramClient, errors, functions, types, utils

from ..models import Post, Source, SourceUnavailable


class TelegramParser:
    def __init__(self, client: TelegramClient | None):
        self.client = client

    async def resolve(self, client: TelegramClient, source: Source):
        if source.invite:
            invitation = await client(functions.messages.CheckChatInviteRequest(source.invite))
            if isinstance(invitation, types.ChatInviteAlready):
                return invitation.chat
            joined = await client(functions.messages.ImportChatInviteRequest(source.invite))
            return joined.chats[0]

        if source.channel_id:
            try:
                return await client.get_entity(types.PeerChannel(source.channel_id))
            except ValueError:
                async for dialog in client.iter_dialogs():
                    if dialog.is_channel and dialog.entity.id == source.channel_id:
                        return dialog.entity
                raise

        if source.username:
            try:
                entity = await client.get_entity("@" + source.username)
                if source.value.startswith("@") or isinstance(entity, (types.Chat, types.Channel)):
                    return entity
            except (ValueError, errors.UsernameInvalidError, errors.UsernameNotOccupiedError):
                if source.value.startswith("@"):
                    raise

        title = source.value.casefold()
        matches = [
            dialog.entity async for dialog in client.iter_dialogs()
            if (dialog.is_channel or dialog.is_group) and dialog.name.casefold() == title
        ]
        if not matches:
            results = await client(functions.contacts.SearchRequest(q=source.value, limit=30))
            matches = [
                chat for chat in results.chats
                if isinstance(chat, (types.Chat, types.Channel)) and chat.title.casefold() == title
            ]
        if len(matches) != 1:
            raise SourceUnavailable("Telegram source title is missing or ambiguous")
        return matches[0]

    async def posts(self, source: Source) -> AsyncIterator[Post]:
        client = self.client
        if client is None:
            raise SourceUnavailable("Telegram history session is unconfigured")

        try:
            if not client.is_connected():
                await client.connect()
            if not await client.is_user_authorized():
                raise SourceUnavailable("Telegram history session needs authorization")

            chat = await self.resolve(client, source)
            if not isinstance(chat, (types.Channel, types.Chat)):
                raise SourceUnavailable("Telegram source is not a channel or group")

            peer_id = utils.get_peer_id(chat)
            username = getattr(chat, "username", None)
            async for message in client.iter_messages(chat):
                if not message.date:
                    continue
                sender = utils.get_display_name(message.sender) if message.sender else ""
                if username:
                    link = f"https://t.me/{username}/{message.id}"
                elif isinstance(chat, types.Channel):
                    link = f"https://t.me/c/{chat.id}/{message.id}"
                else:
                    link = chat.title
                text = message.message
                yield Post(
                    peer_id, message.id, message.date, message.post_author or sender or chat.title,
                    text.strip() if isinstance(text, str) else "", link,
                    tuple(entity.url for entity in getattr(message, "entities", None) or ()
                          if isinstance(entity, types.MessageEntityTextUrl)),
                )
        except (ValueError, OSError, errors.RPCError) as exc:
            raise SourceUnavailable(type(exc).__name__) from exc
