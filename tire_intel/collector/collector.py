"""Poll configured Telegram channels and hand messages to ingestion."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from tire_intel.config import Settings, get_settings
from tire_intel.services.ingestion import IngestionService, ProcessingResult
from tire_intel.utils import get_logger, retry_async

from .base import MessageSource

logger = get_logger("collector")


@dataclass(frozen=True)
class ChannelRunResult:
    channel: str
    collected: int
    processed: list[ProcessingResult]


class ChannelCollector:
    """Collect and process new messages for one or more channels."""

    def __init__(
        self,
        source: MessageSource,
        ingestion: IngestionService,
        settings: Settings | None = None,
    ) -> None:
        self.source = source
        self.ingestion = ingestion
        self.settings = settings or get_settings()

    async def collect_channel(
        self, channel: str, *, backfill: bool = False
    ) -> ChannelRunResult:
        """Collect unseen (or historical) messages from a single channel."""
        min_id = None if backfill else self.ingestion.latest_message_id(channel)
        limit = self.settings.backfill_limit if backfill else self.settings.backfill_limit
        logger.info(
            "collecting channel=%s backfill=%s min_id=%s limit=%s",
            channel,
            backfill,
            min_id,
            limit,
        )

        async def fetch() -> list:
            messages = []
            iterator = (
                self.source.iter_backfill(channel, limit=limit)
                if backfill
                else self.source.iter_new(channel, min_id=min_id, limit=limit)
            )
            async for message in iterator:
                messages.append(message)
            return messages

        try:
            messages = await retry_async(fetch, attempts=3, label=f"collect {channel}")
        except PermissionError as exc:
            logger.error("skipping channel %s: %s", channel, exc)
            return ChannelRunResult(channel=channel, collected=0, processed=[])

        processed = await self.ingestion.process_batch(messages)
        logger.info(
            "channel=%s collected=%d processed=%d",
            channel,
            len(messages),
            len(processed),
        )
        return ChannelRunResult(channel=channel, collected=len(messages), processed=processed)

    async def run_once(self, *, backfill: bool = False) -> list[ChannelRunResult]:
        """Collect all configured channels once."""
        results: list[ChannelRunResult] = []
        for channel in self.settings.channels:
            results.append(await self.collect_channel(channel, backfill=backfill))
        return results

    async def run_forever(self) -> None:
        """Polling loop for near-real-time monitoring."""
        await self.source.connect()
        try:
            while True:
                await self.run_once(backfill=False)
                await asyncio.sleep(self.settings.poll_interval_seconds)
        finally:
            await self.source.close()
