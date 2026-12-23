"""Inventory consumable tests (character changes routed via character_service)."""

import unittest

from tests.helpers import setup_isolated_db, seed_users, create_test_character

setup_isolated_db("inventory")

from services.inventory_service import INVENTORY_SERVICE, ItemType  # noqa: E402
from services.character_service import CHARACTER_SERVICE  # noqa: E402
from database.database import DB  # noqa: E402


class ConsumableTest(unittest.TestCase):
    def setUp(self):
        seed_users(1)
        self.char = create_test_character("InvA", "Human", "Warrior")
        self.cid = self.char.id
        self.item_id = "potion_test"
        DB.execute(
            """INSERT OR IGNORE INTO items (id, name, description, item_type, rarity, value, effects, stackable, max_stack)
               VALUES (?, 'Test Potion', 'test', 'consumable', 'common', 10, '{"heal": 40, "stamina": 15}', 1, 99)""",
            (self.item_id,),
        )

    def grant(self, quantity=2):
        DB.execute(
            "INSERT OR IGNORE INTO inventories (character_id, item_id, quantity, is_equipped) VALUES (?, ?, ?, 0)",
            (self.cid, self.item_id, quantity),
        )
        return DB.fetchone("SELECT id FROM inventories WHERE character_id = ? AND item_id = ?", (self.cid, self.item_id))

    def test_consumable_heals_and_consumes_quantity(self):
        inv = self.grant()
        before = CHARACTER_SERVICE.get_character(self.cid).combat_state.hp
        ok, msg = INVENTORY_SERVICE.use_consumable(self.cid, inv["id"])
        self.assertTrue(ok, msg)
        after = CHARACTER_SERVICE.get_character(self.cid).combat_state.hp
        self.assertGreater(after, before)
        remaining = DB.fetchone("SELECT quantity FROM inventories WHERE id = ?", (inv["id"],))
        self.assertEqual(remaining["quantity"], 1)

    def test_non_consumable_rejected(self):
        DB.execute(
            """INSERT INTO items (id, name, description, item_type, rarity, value, effects, stackable, max_stack)
               VALUES ('sword_test', 'Sword', 'test', 'weapon', 'common', 10, '{}', 1, 1)""",
        )
        DB.execute("INSERT INTO inventories (character_id, item_id, quantity, is_equipped) VALUES (?, 'sword_test', 1, 0)", (self.cid,))
        inv = DB.fetchone("SELECT id FROM inventories WHERE character_id = ? AND item_id = 'sword_test'", (self.cid,))
        ok, _ = INVENTORY_SERVICE.use_consumable(self.cid, inv["id"])
        self.assertFalse(ok)

    def test_missing_item_rejected(self):
        ok, _ = INVENTORY_SERVICE.use_consumable(self.cid, 99999)
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()