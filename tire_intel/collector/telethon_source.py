"""Telethon-backed read-only Telegram message source."""
from __future__ import annotations
from collections.abc import AsyncIterator
from pathlib import Path
from tire_intel.domain.models import CollectedMessage
from tire_intel.utils import get_logger
from .base import message_url

logger = get_logger("collector.telethon")

class TelethonNotAvailable(RuntimeError):
    pass

class TelethonMessageSource:
    def __init__(self, *, api_id: int, api_hash: str, session_path: Path | str, phone: str = "") -> None:
        if not api_id or not api_hash:
            raise TelethonNotAvailable("Set TIRE_TELEGRAM_API_ID and TIRE_TELEGRAM_API_HASH (https://my.telegram.org/apps).")
        try:
            from telethon import TelegramClient  # type: ignore[import-not-found]
        except ImportError as exc:
            raise TelethonNotAvailable("Telethon is not installed: pip install telethon") from exc
        self._client_class = TelegramClient
        self._api_id = api_id
        self._api_hash = api_hash
        self._session_path = str(session_path)
        self._phone = phone
        self.client = None

    async def connect(self) -> None:
        if self.client is None:
            self.client = self._client_class(self._session_path, self._api_id, self._api_hash)
        if not self.client.is_connected():
            await self.client.connect()
        if not await self.client.is_user_authorized():
            if not self._phone:
                raise TelethonNotAvailable("Telegram session is not authorized. Set TIRE_TELEGRAM_PHONE.")
            await self.client.start(phone=self._phone)
        logger.info("Telethon client connected")

    async def _entity(self, channel: str):
        assert self.client is not None
        return await self.client.get_entity(channel.lstrip("@"))

    @staticmethod
    def _convert(channel: str, message: object) -> CollectedMessage:
        message_id = int(getattr(message, "id", 0))
        sender = getattr(message, "sender", None)
        raw = {
            "id": message_id,
            "date": getattr(message, "date", None).isoformat() if getattr(message, "date", None) else None,
            "sender_id": getattr(message, "sender_id", None),
            "sender_username": getattr(sender, "username", None),
            "text": getattr(message, "message", "") or "",
        }
        return CollectedMessage(
            channel=channel.lstrip("@"),
            message_id=message_id,
            date=getattr(message, "date", None),
            text=getattr(message, "message", "") or "",
            url=message_url(channel, message_id),
            sender_username=raw["sender_username"],
            sender_id=raw["sender_id"],
            raw=raw,
        )

    async def iter_new(self, channel: str, min_id: int | None, limit: int) -> AsyncIterator[CollectedMessage]:
        await self.connect()
        entity = await self._entity(channel)
        assert self.client is not None
        try:
            async for message in self.client.iter_messages(entity, min_id=min_id or 0, limit=limit, reverse=True):
                yield self._convert(channel, message)
        except Exception as exc:
            from .errors import to_retryable
            raise to_retryable(exc) from exc

    async def iter_backfill(self, channel: str, limit: int) -> AsyncIterator[CollectedMessage]:
        await self.connect()
        entity = await self._entity(channel)
        assert self.client is not None
        try:
            async for message in self.client.iter_messages(entity, limit=limit, reverse=True):
                yield self._convert(channel, message)
        except Exception as exc:
            from .errors import to_retryable
            raise to_retryable(exc) from exc

    async def close(self) -> None:
        if self.client and self.client.is_connected():
            await self.client.disconnect()
