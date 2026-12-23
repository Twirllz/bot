"""Shop buy/sell tests. Covers the two P7 regressions:

1. Repeat purchases of the same shop item must each succeed (each action gets a
   unique transaction reference instead of being blocked by the global
   idempotency map).
2. Re-running the shop seed must NOT reset item stock (INSERT OR IGNORE /
   ON CONFLICT DO UPDATE instead of INSERT OR REPLACE).

Assertions compare balance/inventory/stock deltas so they are robust to the
character's starting money and item tax.
"""

import unittest

from tests.helpers import setup_isolated_db, create_test_character

setup_isolated_db("shop")

from services.shop_service import SHOP_SERVICE  # noqa: E402
from services.economy_service import ECONOMY_SERVICE, TransactionType  # noqa: E402
from services.inventory_service import INVENTORY_SERVICE  # noqa: E402
from database.database import DB  # noqa: E402


class ShopBuyTest(unittest.TestCase):
    SHOP = "general_store"
    ITEM = "iron_ore"
    PRICE = 25  # general_store tax 2% floors to 0, so balance delta == PRICE

    def setUp(self):
        self.char = create_test_character("ShopA")
        self.cid = self.char.id
        ECONOMY_SERVICE.add_money(self.cid, 100000, TransactionType.ADMIN_ADD, "test setup")
        # dedicated, controlled stock row for the tests
        DB.execute(
            """
            INSERT INTO shop_items (shop_id, item_id, price, stock, is_available)
            VALUES (?, ?, ?, 5, 1)
            ON CONFLICT(shop_id, item_id) DO UPDATE SET price = excluded.price, stock = excluded.stock
            """,
            (self.SHOP, self.ITEM, self.PRICE),
        )

    def stock(self):
        row = DB.fetchone(
            "SELECT stock FROM shop_items WHERE shop_id = ? AND item_id = ?",
            (self.SHOP, self.ITEM),
        )
        return row["stock"]

    def item_id(self):
        row = DB.fetchone(
            "SELECT id FROM shop_items WHERE shop_id = ? AND item_id = ?",
            (self.SHOP, self.ITEM),
        )
        return row["id"]

    def owned_qty(self):
        owned = [i for i in INVENTORY_SERVICE.get_inventory(self.cid) if i.item_id == self.ITEM]
        return sum(i.quantity for i in owned)

    def test_buy_success(self):
        balance_before = ECONOMY_SERVICE.get_balance(self.cid)
        ok, msg = SHOP_SERVICE.buy_item(self.cid, self.SHOP, self.item_id(), 1)
        self.assertTrue(ok, msg)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.cid), balance_before - self.PRICE)
        self.assertEqual(self.owned_qty(), 1)
        self.assertEqual(self.stock(), 4)

    def test_repeat_buy_same_item_succeeds(self):
        ok, _ = SHOP_SERVICE.buy_item(self.cid, self.SHOP, self.item_id(), 1)
        self.assertTrue(ok, "first purchase failed")
        ok, msg = SHOP_SERVICE.buy_item(self.cid, self.SHOP, self.item_id(), 1)
        self.assertTrue(ok, msg)
        self.assertEqual(self.owned_qty(), 2)
        self.assertEqual(self.stock(), 3)

    def test_insufficient_funds_rejected(self):
        DB.execute("UPDATE accounts SET balance = 10 WHERE character_id = ?", (self.cid,))
        before = self.owned_qty()
        ok, msg = SHOP_SERVICE.buy_item(self.cid, self.SHOP, self.item_id(), 1)
        self.assertFalse(ok, msg)
        self.assertEqual(self.owned_qty(), before)

    def test_out_of_stock_rejected(self):
        ok, msg = SHOP_SERVICE.buy_item(self.cid, self.SHOP, self.item_id(), 5)
        self.assertTrue(ok, msg)
        ok, msg = SHOP_SERVICE.buy_item(self.cid, self.SHOP, self.item_id(), 1)
        self.assertFalse(ok, msg)


class ShopSellTest(unittest.TestCase):
    SHOP = "general_store"
    ITEM = "iron_ore"
    SELL_PRICE = 15  # item.value 30 * 0.5

    def setUp(self):
        self.char = create_test_character("ShopB")
        self.cid = self.char.id
        ECONOMY_SERVICE.add_money(self.cid, 100000, TransactionType.ADMIN_ADD, "test setup")

    def owned_qty(self):
        owned = [i for i in INVENTORY_SERVICE.get_inventory(self.cid) if i.item_id == self.ITEM]
        return sum(i.quantity for i in owned)

    def test_sell_success(self):
        ok, msg = INVENTORY_SERVICE.add_item(self.cid, self.ITEM, 2)
        self.assertTrue(ok, msg)
        balance_before = ECONOMY_SERVICE.get_balance(self.cid)
        ok, msg = SHOP_SERVICE.sell_item(self.cid, self.SHOP, self.ITEM, 1)
        self.assertTrue(ok, msg)
        self.assertEqual(self.owned_qty(), 1)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.cid), balance_before + self.SELL_PRICE)

    def test_repeat_sell_same_item_succeeds(self):
        INVENTORY_SERVICE.add_item(self.cid, self.ITEM, 2)
        balance_before = ECONOMY_SERVICE.get_balance(self.cid)
        ok, _ = SHOP_SERVICE.sell_item(self.cid, self.SHOP, self.ITEM, 1)
        self.assertTrue(ok, "first sale failed")
        ok, msg = SHOP_SERVICE.sell_item(self.cid, self.SHOP, self.ITEM, 1)
        self.assertTrue(ok, msg)
        self.assertEqual(self.owned_qty(), 0)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.cid), balance_before + 2 * self.SELL_PRICE)

    def test_sell_not_owned_rejected(self):
        ok, _ = SHOP_SERVICE.sell_item(self.cid, self.SHOP, self.ITEM, 1)
        self.assertFalse(ok)

    def test_seed_does_not_reset_stock(self):
        DB.execute(
            """
            INSERT INTO shop_items (shop_id, item_id, price, stock, is_available)
            VALUES (?, ?, 25, 5, 1)
            ON CONFLICT(shop_id, item_id) DO UPDATE SET stock = excluded.stock
            """,
            (self.SHOP, self.ITEM),
        )
        row = DB.fetchone(
            "SELECT id FROM shop_items WHERE shop_id = ? AND item_id = ?", (self.SHOP, self.ITEM)
        )
        ok, _ = SHOP_SERVICE.buy_item(self.cid, self.SHOP, row["id"], 2)
        self.assertTrue(ok)
        SHOP_SERVICE._init_default_shops()
        after = DB.fetchone(
            "SELECT stock FROM shop_items WHERE shop_id = ? AND item_id = ?", (self.SHOP, self.ITEM)
        )
        self.assertEqual(after["stock"], 3)


if __name__ == "__main__":
    unittest.main()