"""Orchestration of relevance filtering, LLM extraction and validation."""
from __future__ import annotations
from dataclasses import dataclass
from tire_intel.config import Settings, get_settings
from tire_intel.domain.enums import ExtractionStatus
from tire_intel.domain.models import ExtractedListing
from tire_intel.utils import get_logger
from .heuristic import HeuristicSignals, heuristic_signals
from .llm import ExtractionLLM
from .validator import to_extracted_listing

logger = get_logger("extraction")

@dataclass(frozen=True)
class ExtractionOutcome:
    listing: ExtractedListing
    status: ExtractionStatus
    model: str
    prompt_version: str
    signals: HeuristicSignals

class ListingExtractor:
    def __init__(self, llm: ExtractionLLM, settings: Settings | None = None) -> None:
        self.llm = llm
        self.settings = settings or get_settings()

    async def extract(self, text: str, context: dict[str, object] | None = None) -> ExtractionOutcome:
        signals = heuristic_signals(text)
        if not signals.is_tire_related:
            return ExtractionOutcome(listing=ExtractedListing(is_tire_related=False, confidence=0.9), status=ExtractionStatus.IRRELEVANT, model="prefilter", prompt_version=self.settings.prompt_version, signals=signals)
        response = await self.llm.extract(text, context)
        listing = to_extracted_listing(response.payload, text, signals)
        notes = (listing.notes or "").lower()
        if not listing.is_tire_related:
            status = ExtractionStatus.IRRELEVANT
        elif (
            listing.confidence < self.settings.confidence_threshold
            or "conflicts" in notes
            or "not found verbatim" in notes
        ):
            status = ExtractionStatus.NEEDS_REVIEW
        else:
            status = ExtractionStatus.PROCESSED
        return ExtractionOutcome(listing=listing, status=status, model=response.model, prompt_version=self.settings.prompt_version, signals=signals)
