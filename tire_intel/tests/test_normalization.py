import unittest

from tire_intel.domain.enums import Condition, Currency, PriceType
from tire_intel.normalization import (
    detect_price_type,
    normalize_brand,
    normalize_condition,
    normalize_dimensions,
    normalize_phone,
    normalize_text,
    parse_dimensions,
    parse_price,
)


class NormalizationTests(unittest.TestCase):
    def test_normalize_persian_digits_and_text(self):
        self.assertEqual(normalize_text("قیمت ۱,۲۵۰,۰۰۰ تومان"), "قیمت 1,250,000 تومان")

    def test_parse_dimensions_variants(self):
        self.assertEqual(parse_dimensions("205/55R16"), "205/55R16")
        self.assertEqual(parse_dimensions("205 55 16"), "205/55R16")
        self.assertEqual(parse_dimensions("سایز ۲۰۵/۵۵R۱۶"), "205/55R16")
        self.assertIsNone(parse_dimensions("call 09123456789"))

    def test_normalize_dimensions_keeps_unknown(self):
        self.assertEqual(normalize_dimensions(None), "Unknown")
        self.assertEqual(normalize_dimensions("unknown"), "Unknown")

    def test_parse_price_toman(self):
        parsed = parse_price("قیمت ۱,۲۵۰,۰۰۰ تومان")
        self.assertEqual(parsed.amount_minor, 125000000)
        self.assertEqual(parsed.currency, Currency.TMN)
        self.assertEqual(parsed.price_type, PriceType.ACTUAL)

    def test_parse_promotional_and_estimated(self):
        promo = parse_price("قیمت ویژه 2,000,000 تومان")
        self.assertEqual(promo.price_type, PriceType.PROMOTIONAL)
        est = parse_price("قیمت تقریبی 450 هزار تومان")
        self.assertEqual(est.price_type, PriceType.ESTIMATED)
        self.assertEqual(est.amount_minor, 45000000)

    def test_no_price_not_invented(self):
        parsed = parse_price("لاستیک میشلن موجوده تماس بگیرید")
        self.assertIsNone(parsed.amount_minor)

    def test_normalize_phone_iran(self):
        self.assertEqual(normalize_phone("۰۹۱۲-۳۴۵ ۶۷۸۹"), "+989123456789")
        self.assertEqual(normalize_phone("+98 912 345 6789"), "+989123456789")
        self.assertIsNone(normalize_phone("123"))

    def test_brand_and_condition(self):
        self.assertEqual(normalize_brand("میشلن"), "Michelin")
        self.assertEqual(normalize_condition("لاستیک دست دوم"), Condition.USED)
        self.assertEqual(normalize_condition("آکبند"), Condition.NEW)
        self.assertEqual(detect_price_type("حدود 3 میلیون"), PriceType.ESTIMATED)


if __name__ == "__main__":
    unittest.main()
