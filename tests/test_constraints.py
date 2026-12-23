"""Phase 3 / P11: the database is the last line of defense.

SQLite can't ``ALTER TABLE ADD CHECK``, so legacy deployments get the same
invariants via triggers + a unique index (``_migrate_constraints``). Fresh
databases carry CHECK constraints directly. These tests prove the database
itself rejects invariant violations even if a service forgets to check.
"""

import sqlite3
import unittest

from tests.helpers import setup_isolated_db, seed_users, create_test_character

setup_isolated_db("constraints")

from database.database import DB  # noqa: E402
from services.inventory_service import INVENTORY_SERVICE  # noqa: E402
from services.combat_service import COMBAT_SERVICE, CombatSessionType  # noqa: E402


class AccountsBalanceTest(unittest.TestCase):
    def setUp(self):
        self.char = create_test_character("Con_Acc")
        self.cid = self.char.id

    def test_legit_positive_balance_still_works(self):
        DB.execute("UPDATE accounts SET balance = 100 WHERE character_id = ?", (self.cid,))
        self.assertEqual(
            DB.fetchone("SELECT balance FROM accounts WHERE character_id = ?", (self.cid,))["balance"], 100
        )

    def test_balance_cannot_be_decremented_below_zero(self):
        DB.execute("UPDATE accounts SET balance = 3 WHERE character_id = ?", (self.cid,))
        with self.assertRaises(sqlite3.IntegrityError):
            DB.execute("UPDATE accounts SET balance = -1 WHERE character_id = ?", (self.cid,))

    def test_balance_zero_after_full_spend_is_allowed(self):
        DB.execute("UPDATE accounts SET balance = 0 WHERE character_id = ?", (self.cid,))
        self.assertEqual(
            DB.fetchone("SELECT balance FROM accounts WHERE character_id = ?", (self.cid,))["balance"], 0
        )

    def test_negative_balance_insert_blocked(self):
        with self.assertRaises(sqlite3.IntegrityError):
            DB.execute("INSERT INTO accounts (character_id, balance) VALUES (999999, -5)")


class InventoryQuantityTest(unittest.TestCase):
    def setUp(self):
        self.char = create_test_character("Con_Inv")
        self.cid = self.char.id
        self.item_id = "potion_p11"
        DB.execute(
            """INSERT OR IGNORE INTO items (id, name, description, item_type, rarity, value, effects, stackable, max_stack)
               VALUES (?, 'P11 Potion', 'test', 'consumable', 'common', 10, '{"heal": 40}', 1, 99)""",
            (self.item_id,),
        )
        DB.execute(
            "INSERT OR IGNORE INTO inventories (character_id, item_id, quantity, is_equipped) VALUES (?, ?, 2, 0)",
            (self.cid, self.item_id),
        )

    def inv(self):
        return DB.fetchone("SELECT id, quantity FROM inventories WHERE character_id = ? AND item_id = ?", (self.cid, self.item_id))

    def test_legit_quantity_update_works(self):
        self.assertTrue(INVENTORY_SERVICE.remove_item(self.cid, self.item_id, 1)[0])
        self.assertEqual(self.inv()["quantity"], 1)

    def test_quantity_cannot_go_negative(self):
        with self.assertRaises(sqlite3.IntegrityError):
            DB.execute("UPDATE inventories SET quantity = -1 WHERE id = ?", (self.inv()["id"],))

    def test_negative_quantity_insert_blocked(self):
        with self.assertRaises(sqlite3.IntegrityError):
            DB.execute(
                "INSERT INTO inventories (character_id, item_id, quantity, is_equipped) VALUES (?, ?, -3, 0)",
                (self.cid, self.item_id),
            )


class CharacterInvariantTest(unittest.TestCase):
    def setUp(self):
        self.char = create_test_character("Con_Char")
        self.cid = self.char.id

    def test_level_cannot_go_below_one(self):
        with self.assertRaises(sqlite3.IntegrityError):
            DB.execute("UPDATE characters SET level = 0 WHERE id = ?", (self.cid,))

    def test_xp_cannot_be_negative(self):
        with self.assertRaises(sqlite3.IntegrityError):
            DB.execute("UPDATE characters SET xp = -1 WHERE id = ?", (self.cid,))

    def test_hp_cannot_be_negative(self):
        with self.assertRaises(sqlite3.IntegrityError):
            DB.execute("UPDATE characters SET hp = -1 WHERE id = ?", (self.cid,))

    def test_legit_level_up_works(self):
        DB.execute("UPDATE characters SET level = 2, xp = 100 WHERE id = ?", (self.cid,))
        row = DB.fetchone("SELECT level, xp FROM characters WHERE id = ?", (self.cid,))
        self.assertEqual((row["level"], row["xp"]), (2, 100))


class CombatParticipantUniqueTest(unittest.TestCase):
    def setUp(self):
        self.c1 = create_test_character("Con_P1")
        self.c2 = create_test_character("Con_P2")
        self.sid = COMBAT_SERVICE.create_session(
            CombatSessionType.DUEL,
            initiator_id=1,
            participants=[
                {"character_id": self.c1.id, "team_id": 1},
                {"character_id": self.c2.id, "team_id": 2},
            ],
            settings={"max_rounds": 3},
        )

    def test_session_creation_works(self):
        self.assertIsNotNone(self.sid)
        count = DB.fetchone(
            "SELECT COUNT(*) c FROM combat_participants WHERE session_id = ?", (self.sid,)
        )["c"]
        self.assertEqual(count, 2)

    def test_character_cannot_join_same_session_twice(self):
        with self.assertRaises(sqlite3.IntegrityError):
            DB.execute(
                "INSERT INTO combat_participants (session_id, character_id, team_id, position) VALUES (?, ?, 1, 9)",
                (self.sid, self.c1.id),
            )


class MigrationInstalledTest(unittest.TestCase):
    def test_invariants_installed(self):
        for obj in (
            ("trg_balance_nonnegative_insert", "trigger"),
            ("trg_balance_nonnegative_update", "trigger"),
            ("trg_inventory_quantity_nonnegative_insert", "trigger"),
            ("trg_character_level_insert", "trigger"),
            ("trg_character_xp_update", "trigger"),
            ("trg_character_hp_update", "trigger"),
            ("uq_combat_participants", "index"),
        ):
            row = DB.fetchone(
                "SELECT name FROM sqlite_master WHERE type = ? AND name = ?", (obj[1], obj[0])
            )
            self.assertIsNotNone(row, f"{obj[0]} not installed")
        self.assertIsNotNone(
            DB.fetchone("SELECT value FROM system_settings WHERE key = 'constraints_v3_migrated'")
        )


if __name__ == "__main__":
    unittest.main()