"""End-to-end orchestration: raw message -> extraction -> persistence."""
from __future__ import annotations
import asyncio
from dataclasses import dataclass
from sqlalchemy.orm import Session, sessionmaker
from tire_intel.config import Settings, get_settings
from tire_intel.db.repositories import add_price_record, latest_message_id, list_pending_messages, mark_message, register_message, resolve_seller, save_extraction, upsert_product
from tire_intel.db.schema import RawMessage
from tire_intel.domain.enums import ExtractionStatus
from tire_intel.domain.models import CollectedMessage
from tire_intel.extraction.extractor import ListingExtractor
from tire_intel.utils import get_logger
from .normalization import to_normalized_listing

logger = get_logger("ingestion")

@dataclass(frozen=True)
class ProcessingResult:
    channel: str
    message_id: int
    status: ExtractionStatus
    product_id: int | None = None
    price_record_id: int | None = None
    reason: str | None = None

    @property
    def ok(self) -> bool:
        return self.status in {ExtractionStatus.PROCESSED, ExtractionStatus.IRRELEVANT, ExtractionStatus.NEEDS_REVIEW}

def _to_collected(row: RawMessage) -> CollectedMessage:
    return CollectedMessage(channel=row.channel.ref, message_id=row.message_id, date=row.published_at, text=row.text, url=row.url, raw=dict(row.raw_json or {}), sender_username=(row.raw_json or {}).get("sender_username"), sender_id=(row.raw_json or {}).get("sender_id"))

class IngestionService:
    def __init__(self, session_factory: sessionmaker[Session], extractor: ListingExtractor, settings: Settings | None = None) -> None:
        self.session_factory = session_factory
        self.extractor = extractor
        self.settings = settings or get_settings()

    def latest_message_id(self, channel_ref: str) -> int | None:
        with self.session_factory() as session:
            return latest_message_id(session, channel_ref)

    async def process(self, collected: CollectedMessage) -> ProcessingResult:
        with self.session_factory() as session:
            row = register_message(session, collected)
            session.commit()
            if row is None:
                return ProcessingResult(collected.channel, collected.message_id, ExtractionStatus.IRRELEVANT, reason="duplicate message")
            row_id = row.id
        return await self._process_row(row_id)

    async def _process_row(self, row_id: int) -> ProcessingResult:
        with self.session_factory() as session:
            row = session.get(RawMessage, row_id)
            if row is None:
                raise ValueError(f"message row {row_id} disappeared")
            collected = _to_collected(row)
            channel_ref = row.channel.ref
            context = {"channel": channel_ref, "message_id": row.message_id, "published_at": row.published_at.isoformat(), "url": row.url}
        try:
            outcome = await self.extractor.extract(collected.text, context)
        except Exception as exc:
            logger.exception("extraction failed for %s/%s", channel_ref, collected.message_id)
            with self.session_factory() as session:
                row = session.get(RawMessage, row_id)
                mark_message(session, row, ExtractionStatus.FAILED, error=f"{type(exc).__name__}: {exc}")
                session.commit()
            return ProcessingResult(channel_ref, collected.message_id, ExtractionStatus.FAILED, reason=str(exc)[:500])
        with self.session_factory() as session:
            row = session.get(RawMessage, row_id)
            if row is None:
                raise ValueError(f"message row {row_id} disappeared")
            mark_message(session, row, outcome.status, error=outcome.listing.notes)
            listing = to_normalized_listing(outcome.listing, row.text)
            save_extraction(session, row, outcome.listing, status=outcome.status, model=outcome.model, prompt_version=outcome.prompt_version, normalized=listing.model_dump(mode="json"))
            if outcome.status is ExtractionStatus.IRRELEVANT:
                session.commit()
                return ProcessingResult(channel_ref, row.message_id, outcome.status)
            product = upsert_product(session, listing)
            seller = resolve_seller(session, listing.seller, channel_ref, confidence=listing.confidence)
            record = add_price_record(session, listing, product, seller, row)
            session.commit()
            return ProcessingResult(channel_ref, row.message_id, outcome.status, product_id=product.id, price_record_id=record.id if record else None, reason=outcome.listing.notes)

    async def process_batch(self, messages: list[CollectedMessage], concurrency: int | None = None) -> list[ProcessingResult]:
        limit = max(1, concurrency or self.settings.extraction_concurrency)
        semaphore = asyncio.Semaphore(limit)
        async def guarded(message: CollectedMessage) -> ProcessingResult:
            async with semaphore:
                return await self.process(message)
        return list(await asyncio.gather(*(guarded(m) for m in messages)))

    async def reprocess_pending(self, limit: int = 50) -> list[ProcessingResult]:
        with self.session_factory() as session:
            rows = list_pending_messages(session, limit=limit)
            ids = [row.id for row in rows]
        results: list[ProcessingResult] = []
        for row_id in ids:
            results.append(await self._process_row(row_id))
        return results
