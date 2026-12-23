import asyncio
import unittest

from tire_intel.domain.enums import ExtractionStatus
from tire_intel.extraction import HeuristicLLM, ListingExtractor, StaticLLM


class ExtractionTests(unittest.TestCase):
    def test_heuristic_extracts_known_fields_and_keeps_unknown(self):
        extractor = ListingExtractor(HeuristicLLM())
        text = "لاستیک میشلن 205/55R16 نو قیمت ۱,۲۵۰,۰۰۰ تومان موجود. تماس ۰۹۱۲۳۴۵۶۷۸۹ @tire_center"
        outcome = asyncio.run(extractor.extract(text))
        self.assertEqual(outcome.status, ExtractionStatus.NEEDS_REVIEW)  # heuristic confidence below default threshold
        self.assertTrue(outcome.listing.is_tire_related)
        self.assertEqual(outcome.listing.brand, "Michelin")
        self.assertEqual(outcome.listing.dimensions, "205/55R16")
        self.assertEqual(outcome.listing.model, "Unknown")
        self.assertEqual(outcome.listing.seller.phone, "+989123456789")
        self.assertIsNotNone(outcome.listing.price_text)

    def test_irrelevant_message_rejected(self):
        extractor = ListingExtractor(HeuristicLLM())
        outcome = asyncio.run(extractor.extract("سلام دوستان امروز هوا خوبه"))
        self.assertEqual(outcome.status, ExtractionStatus.IRRELEVANT)
        self.assertFalse(outcome.listing.is_tire_related)

    def test_llm_output_without_evidence_is_flagged(self):
        payload = {
            "is_tire_related": True,
            "brand": "Michelin",
            "model": "Unknown",
            "dimensions": "205/55R16",
            "tire_type": "Unknown",
            "country": "Unknown",
            "condition": "new",
            "price_text": "99999999",  # not in message
            "currency": "TMN",
            "price_type": "actual",
            "quantity": None,
            "availability": "in_stock",
            "extra_specs": {},
            "seller": {
                "business_name": "Unknown",
                "telegram_username": None,
                "telegram_id": None,
                "phone": None,
                "whatsapp": None,
                "location": "Unknown",
                "raw_contact": None,
            },
            "confidence": 0.99,
            "evidence": {"price": "99999999"},
        }
        extractor = ListingExtractor(StaticLLM(payload))
        outcome = asyncio.run(extractor.extract("لاستیک میشلن 205/55R16 نو تماس بگیرید"))
        self.assertEqual(outcome.status, ExtractionStatus.NEEDS_REVIEW)
        self.assertIn("not found", (outcome.listing.notes or "").lower())


if __name__ == "__main__":
    unittest.main()
