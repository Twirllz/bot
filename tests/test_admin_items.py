"""Admin Items tab (read-only v1).

Item Definition (id/key, name, type, rarity, value, stack limits, bonuses,
effects, requirements) is kept separate from Item Instances (which
characters hold how many, how much is equipped). No grants/removals/edits
exist in this phase; the only gate is ADMIN_ITEMS_VIEW and an item id from a
callback is never trusted on its own.

Tests are delta-scoped: the suite shares one SQLite file per process, so item
lookups and pagination are constrained to ids this module owns.
"""

import itertools
import os
import unittest

from tests.helpers import setup_isolated_db, seed_users, create_test_character

setup_isolated_db("admin_items")

from database.database import DB  # noqa: E402
from services.admin_item_service import (  # noqa: E402
    ADMIN_ITEMS,
    format_admin_items_panel,
    format_admin_item_definition,
    format_admin_item_owners,
)
from services.permissions import PERMISSION_SERVICE, Role  # noqa: E402


OWNER_TID = 1
ADMIN_TID = 70005
SEQ = itertools.count(1)


def _seed_admin():
    seed_users(OWNER_TID, ADMIN_TID)
    PERMISSION_SERVICE.set_role(ADMIN_TID, Role.ADMIN, assigned_by=OWNER_TID)
    return ADMIN_TID


def _insert_item(item_id: str, name: str, rarity="common", value=10,
                 max_stack=99, effects=None):
    DB.execute(
        """
        INSERT INTO items (id, name, item_type, sub_type, rarity, value,
                           max_stack, effects)
        VALUES (?, ?, 'weapon', 'sword', ?, ?, ?, ?)
        """,
        (item_id, name, rarity, value, max_stack,
         effects or "{}",),
    )


def _give(character_id: int, item_id: str, quantity: int, equipped=False):
    DB.execute(
        """
        INSERT INTO inventories (character_id, item_id, quantity, is_equipped)
        VALUES (?, ?, ?, ?)
        """,
        (character_id, item_id, quantity, 1 if equipped else 0),
    )


class AdminItemsPermissionGateTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.hero = create_test_character("ITP1", "Human", "Warrior")
        self.item_id = f"gate_sword_{next(SEQ)}"
        _insert_item(self.item_id, "Gate Sword")

    def test_player_sees_nothing(self):
        viewer = self.hero.telegram_id
        self.assertIsNone(ADMIN_ITEMS.list_items(viewer_id=viewer))
        self.assertIsNone(
            ADMIN_ITEMS.get_item_definition(viewer_id=viewer, item_id=self.item_id)
        )
        self.assertIsNone(
            ADMIN_ITEMS.get_item_owners(viewer_id=viewer, item_id=self.item_id)
        )

    def test_gm_has_no_admin_items_view_permission(self):
        gm = 90082
        seed_users(gm)
        PERMISSION_SERVICE.set_role(gm, Role.GM, assigned_by=OWNER_TID)
        self.assertIsNone(ADMIN_ITEMS.list_items(viewer_id=gm))

    def test_admin_can_list(self):
        panel = ADMIN_ITEMS.list_items(viewer_id=self.admin, search=self.item_id)
        self.assertIsNotNone(panel)
        self.assertEqual(panel["total"], 1)
        self.assertEqual(panel["entries"][0]["id"], self.item_id)

    def test_callback_item_id_never_trusted_alone(self):
        # A player knows a valid item id; the service re-checks permissions.
        self.assertIsNone(
            ADMIN_ITEMS.get_item_definition(
                viewer_id=self.hero.telegram_id, item_id=self.item_id,
            )
        )


class AdminItemListTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.nb = next(SEQ)
        self.prefix = f"itm{self.nb}"
        self.item_ids = [f"{self.prefix}_{i:03d}" for i in range(1, 26)]
        for i, item_id in enumerate(self.item_ids):
            _insert_item(item_id, f"ItemTest{self.nb}{i:02d}", rarity="rare", value=100 + i)

    def test_search_by_exact_id(self):
        panel = ADMIN_ITEMS.list_items(
            viewer_id=self.admin, search=self.item_ids[4]
        )
        self.assertEqual(panel["total"], 1)
        self.assertEqual(panel["entries"][0]["id"], self.item_ids[4])

    def test_search_by_name_substring(self):
        panel = ADMIN_ITEMS.list_items(
            viewer_id=self.admin, search=f"ItemTest{self.nb}0"
        )
        self.assertEqual(panel["total"], 10)  # i 0..9 share the 0 suffix
        many = ADMIN_ITEMS.list_items(
            viewer_id=self.admin, search=f"ItemTest{self.nb}"
        )
        self.assertEqual(many["total"], 25)

    def test_pagination_shape_and_cap(self):
        panel = ADMIN_ITEMS.list_items(
            viewer_id=self.admin, page=1, page_size=10, search=f"ItemTest{self.nb}"
        )
        self.assertEqual(panel["total"], 25)
        self.assertEqual(len(panel["entries"]), 10)
        self.assertEqual(panel["total_pages"], 3)
        last = ADMIN_ITEMS.list_items(
            viewer_id=self.admin, page=3, page_size=10, search=f"ItemTest{self.nb}"
        )
        self.assertEqual(len(last["entries"]), 5)
        cap = ADMIN_ITEMS.list_items(
            viewer_id=self.admin, page=1, page_size=999, search=f"ItemTest{self.nb}"
        )
        self.assertEqual(cap["page_size"], 20)

    def test_fields_surface_rarity_value_stack_count(self):
        panel = ADMIN_ITEMS.list_items(
            viewer_id=self.admin, search=self.item_ids[0]
        )
        entry = panel["entries"][0]
        self.assertEqual(entry["rarity"], "rare")
        self.assertEqual(entry["value"], 100)
        self.assertEqual(entry["max_stack"], 99)
        self.assertIn("total_quantity", entry)
        self.assertIn("equipped_quantity", entry)
        self.assertIn("holder_count", entry)

    def test_inventory_aggregates_counted(self):
        hero = create_test_character("ITL1", "Human", "Warrior")
        _give(hero.id, self.item_ids[0], 2, equipped=True)
        _give(hero.id, self.item_ids[0], 3)  # separate stack row
        second = create_test_character("ITL2", "Elf", "Healer")
        _give(second.id, self.item_ids[0], 5)
        panel = ADMIN_ITEMS.list_items(
            viewer_id=self.admin, search=self.item_ids[0]
        )
        entry = panel["entries"][0]
        self.assertEqual(entry["total_quantity"], 10)
        self.assertEqual(entry["equipped_quantity"], 2)
        self.assertEqual(entry["holder_count"], 2)


class AdminItemDefinitionTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.item_id = f"crystal_sword_c{next(SEQ)}"
        _insert_item(
            self.item_id, "Crystal Sword", rarity="legendary", value=9999,
            max_stack=1,
            effects='{"attack_boost": 20, "special": "freeze"}',
        )
        self.hero = create_test_character("ITD1", "Human", "Warrior")
        _give(self.hero.id, self.item_id, 1, equipped=True)

    def test_definition_fields_and_json_decoded(self):
        d = ADMIN_ITEMS.get_item_definition(
            viewer_id=self.admin, item_id=self.item_id
        )
        self.assertIsNotNone(d)
        self.assertEqual(d["id"], self.item_id)
        self.assertEqual(d["name"], "Crystal Sword")
        self.assertEqual(d["rarity"], "legendary")
        self.assertEqual(int(d["value"]), 9999)
        self.assertEqual(d["max_stack"], 1)
        self.assertEqual(d["effects"], {"attack_boost": 20, "special": "freeze"})
        self.assertIn("attack_bonus", d)

    def test_definition_inventory_aggregates(self):
        d = ADMIN_ITEMS.get_item_definition(
            viewer_id=self.admin, item_id=self.item_id
        )
        self.assertEqual(d["inventory"]["holders"], 1)
        self.assertEqual(d["inventory"]["total_quantity"], 1)
        self.assertEqual(d["inventory"]["equipped_quantity"], 1)

    def test_unknown_item_returns_none(self):
        self.assertIsNone(
            ADMIN_ITEMS.get_item_definition(viewer_id=self.admin, item_id="nope_missing")
        )


class AdminItemOwnersTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.item_id = f"ownership_ring_{next(SEQ)}"
        _insert_item(self.item_id, "Ownership Ring")
        self.a = create_test_character("ITO1", "Human", "Warrior")
        self.b = create_test_character("ITO2", "Elf", "Healer")
        _give(self.a.id, self.item_id, 2, equipped=True)
        _give(self.a.id, self.item_id, 1)
        _give(self.b.id, self.item_id, 4)

    def test_owners_list_shape(self):
        data = ADMIN_ITEMS.get_item_owners(
            viewer_id=self.admin, item_id=self.item_id
        )
        self.assertEqual(data["holders"], 2)
        self.assertEqual(data["total_quantity"], 7)
        self.assertEqual(data["equipped_quantity"], 2)
        char_ids = {o["character_id"] for o in data["owners"]}
        self.assertEqual(len(char_ids), 2)
        self.assertIn(self.a.id, char_ids)
        a_qty = sum(o["quantity"] for o in data["owners"] if o["character_id"] == self.a.id)
        a_equipped = any(o["equipped"] for o in data["owners"] if o["character_id"] == self.a.id)
        self.assertEqual(a_qty, 3)
        self.assertTrue(a_equipped)

    def test_owners_for_unknown_item(self):
        self.assertIsNone(
            ADMIN_ITEMS.get_item_owners(viewer_id=self.admin, item_id="no_such")
        )


class AdminItemsReadOnlyTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        _insert_item(f"ro_item_{next(SEQ)}", "RO Item")

    def test_service_source_contains_no_writes(self):
        path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "services", "admin_item_service.py",
        )
        with open(path, encoding="utf-8") as fh:
            source = fh.read()
        for token in ("INSERT INTO", "UPDATE ", "DELETE FROM", "DROP TABLE"):
            self.assertNotIn(token, source, f"read-only contract broken: {token}")

    def test_no_mutator_methods_exposed(self):
        for name in dir(ADMIN_ITEMS):
            if name.startswith("_"):
                continue
            for banned in ("grant", "remove", "edit", "add", "delete", "update", "give"):
                self.assertNotIn(
                    banned, name.lower(),
                    f"mutator-like method found: {name}",
                )

    def test_repeated_reads_do_not_mutate(self):
        id_to_look = ADMIN_ITEMS.list_items(viewer_id=self.admin)["entries"][0]["id"]
        before = ADMIN_ITEMS.get_item_definition(viewer_id=self.admin, item_id=id_to_look)
        ADMIN_ITEMS.get_item_owners(viewer_id=self.admin, item_id=id_to_look)
        after = ADMIN_ITEMS.get_item_definition(viewer_id=self.admin, item_id=id_to_look)
        self.assertEqual(
            before["inventory"]["total_quantity"],
            after["inventory"]["total_quantity"],
        )


class AdminItemFormatterTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.item_id = f"format_item_{next(SEQ)}"
        _insert_item(self.item_id, "Format Item", rarity="epic", value=250)
        hero = create_test_character("ITF1", "Human", "Warrior")
        _give(hero.id, self.item_id, 1, equipped=True)

    def test_formatters_render(self):
        panel = ADMIN_ITEMS.list_items(viewer_id=self.admin, search=self.item_id)
        self.assertIn("Items", format_admin_items_panel(panel))
        detail = ADMIN_ITEMS.get_item_definition(
            viewer_id=self.admin, item_id=self.item_id
        )
        text = format_admin_item_definition(detail)
        self.assertIn("Item Definition", text)
        self.assertIn("Format Item", text)
        owners = ADMIN_ITEMS.get_item_owners(
            viewer_id=self.admin, item_id=self.item_id
        )
        self.assertIn("Item Instances", format_admin_item_owners(owners))


if __name__ == "__main__":
    unittest.main()