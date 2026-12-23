"""Message source interface used by the collector."""
from __future__ import annotations
from collections.abc import AsyncIterator
from typing import Protocol
from tire_intel.domain.models import CollectedMessage

class MessageSource(Protocol):
    async def connect(self) -> None: ...
    async def iter_new(self, channel: str, min_id: int | None, limit: int) -> AsyncIterator[CollectedMessage]: ...
    async def iter_backfill(self, channel: str, limit: int) -> AsyncIterator[CollectedMessage]: ...
    async def close(self) -> None: ...

def message_url(channel: str, message_id: int) -> str:
    ref = str(channel).lstrip("@")
    if ref.lstrip("-").isdigit() and ref.startswith("-100"):
        return f"https://t.me/c/{ref[4:]}/{message_id}"
    return f"https://t.me/{ref}/{message_id}"
