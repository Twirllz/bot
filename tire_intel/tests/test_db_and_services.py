import asyncio
import unittest
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from tire_intel.db.engine import make_engine
from tire_intel.db.repositories import add_price_record, register_message, resolve_seller, upsert_product
from tire_intel.db.schema import Base, PriceRecord
from tire_intel.domain.enums import Condition, Currency, PriceType
from tire_intel.domain.models import CollectedMessage, ExtractedSeller, NormalizedListing
from tire_intel.extraction import HeuristicLLM, ListingExtractor
from tire_intel.services.ingestion import IngestionService
from tire_intel.services.price_intelligence import compare_sellers, detect_anomalies, market_summary


def make_session() -> Session:
    engine = make_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return Session(engine)


class DbAndServiceTests(unittest.TestCase):
    def test_message_dedupe(self):
        session = make_session()
        msg = CollectedMessage(channel="ch1", message_id=10, date=datetime(2026, 1, 1), text="hello")
        self.assertIsNotNone(register_message(session, msg))
        session.commit()
        self.assertIsNone(register_message(session, msg))

    def test_seller_merge_by_exact_identifier_not_name(self):
        session = make_session()
        seller_a = ExtractedSeller(business_name="Tire Shop", telegram_username="shop1", phone="+989121111111")
        seller_b = ExtractedSeller(business_name="Tire Shop", telegram_username="shop1", phone=None)
        seller_c = ExtractedSeller(business_name="Tire Shop", telegram_username="shop2", phone="+989122222222")

        p1 = resolve_seller(session, seller_a, "ch1")
        session.commit()
        p2 = resolve_seller(session, seller_b, "ch1")
        session.commit()
        p3 = resolve_seller(session, seller_c, "ch1")
        session.commit()

        self.assertEqual(p1.id, p2.id)
        self.assertNotEqual(p1.id, p3.id)
        self.assertEqual(p2.phone, "+989121111111")

    def test_price_record_is_append_only_and_idempotent_per_source(self):
        session = make_session()
        row = register_message(
            session,
            CollectedMessage(channel="ch1", message_id=1, date=datetime(2026, 1, 1), text="msg"),
        )
        listing = NormalizedListing(
            brand="Michelin",
            model="Pilot",
            dimensions="205/55R16",
            condition=Condition.NEW,
            amount_minor=100000,
            currency=Currency.TMN,
            price_type=PriceType.ACTUAL,
            seller=ExtractedSeller(business_name="A", telegram_username="a"),
        )
        product = upsert_product(session, listing)
        seller = resolve_seller(session, listing.seller, "ch1")
        r1 = add_price_record(session, listing, product, seller, row)
        r2 = add_price_record(session, listing, product, seller, row)
        session.commit()
        self.assertIsNotNone(r1)
        self.assertIsNone(r2)
        count = session.query(PriceRecord).count()
        self.assertEqual(count, 1)

    def test_price_intelligence_same_specs(self):
        session = make_session()
        # two sellers, same product/currency
        base = dict(
            brand="Michelin",
            model="Pilot",
            dimensions="205/55R16",
            condition=Condition.NEW,
            currency=Currency.TMN,
            price_type=PriceType.ACTUAL,
        )
        p = upsert_product(session, NormalizedListing(**base, amount_minor=100))
        s1 = resolve_seller(session, ExtractedSeller(business_name="S1", telegram_username="s1"), "ch")
        s2 = resolve_seller(session, ExtractedSeller(business_name="S2", telegram_username="s2"), "ch")
        for i, (seller, amount) in enumerate([(s1, 10000), (s2, 12000), (s1, 9000)]):
            row = register_message(
                session,
                CollectedMessage(channel="ch", message_id=100 + i, date=datetime(2026, 1, 1) + timedelta(days=i), text=f"m{i}"),
            )
            add_price_record(session, NormalizedListing(**base, amount_minor=amount), p, seller, row)
        session.commit()

        summary = market_summary(session, p.id, "TMN")
        self.assertEqual(summary.min_minor, 9000)
        self.assertEqual(summary.max_minor, 12000)
        self.assertEqual(summary.sample_size, 3)
        self.assertEqual(summary.latest.amount_minor, 9000)

        compared = compare_sellers(session, p.id, "TMN")
        self.assertEqual([c["seller_name"] for c in compared], ["S1", "S2"])
        self.assertEqual(compared[0]["amount_minor"], 9000)  # latest per seller

    def test_anomaly_detection(self):
        session = make_session()
        base = dict(brand="X", model="Y", dimensions="205/55R16", condition=Condition.NEW, currency=Currency.TMN, price_type=PriceType.ACTUAL)
        p = upsert_product(session, NormalizedListing(**base, amount_minor=100))
        s = resolve_seller(session, ExtractedSeller(business_name="S", telegram_username="s"), "ch")
        amounts = [10000, 10500, 9800, 3000]  # last is anomalously low
        for i, amount in enumerate(amounts):
            row = register_message(session, CollectedMessage(channel="ch", message_id=i + 1, date=datetime(2026, 1, i + 1), text=f"m{i}"))
            add_price_record(session, NormalizedListing(**base, amount_minor=amount), p, s, row)
        session.commit()
        anomalies = detect_anomalies(session, p.id, "TMN")
        self.assertTrue(any(a["kind"] == "low" and a["amount_minor"] == 3000 for a in anomalies))

    def test_ingestion_end_to_end_with_heuristic(self):
        engine = make_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        from sqlalchemy.orm import sessionmaker
        factory = sessionmaker(bind=engine, expire_on_commit=False)
        svc = IngestionService(factory, ListingExtractor(HeuristicLLM()))
        msg = CollectedMessage(
            channel="tirechan",
            message_id=55,
            date=datetime(2026, 1, 2),
            text="لاستیک میشلن 205/55R16 نو قیمت ۱,۲۵۰,۰۰۰ تومان موجود. تماس ۰۹۱۲۳۴۵۶۷۸۹ @tire_center",
            url="https://t.me/tirechan/55",
        )
        result = asyncio.run(svc.process(msg))
        self.assertIsNotNone(result.product_id)
        self.assertIsNotNone(result.price_record_id)
        # duplicate
        result2 = asyncio.run(svc.process(msg))
        self.assertEqual(result2.reason, "duplicate message")


if __name__ == "__main__":
    unittest.main()
