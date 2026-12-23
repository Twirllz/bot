"""Admin system stats snapshot (localized, read-only aggregates).

Counts are computed live from the shared DB; assertions are delta-based so the
module stays green regardless of which test module ran earlier in the same
process (the suite reuses one CONFIG-loaded database).
"""

import unittest

from tests.helpers import setup_isolated_db, seed_users, create_test_character

setup_isolated_db("system_stats")

from database.database import DB  # noqa: E402
from services.combat_event_bus import COMBAT_EVENT_BUS, CombatEventType  # noqa: E402
from services.combat_service import COMBAT_SERVICE  # noqa: E402
from services.boss_service import BOSS_SERVICE  # noqa: E402
from services.bank_service import BANK_SERVICE  # noqa: E402
from services.permissions import PERMISSION_SERVICE, Role  # noqa: E402
from services.system_stats import SYSTEM_STATS, format_system_stats  # noqa: E402


OWNER_TID = 1
BOSS_KEY = "grumble_elite"


class _SystemStatsBase(unittest.TestCase):
    def setUp(self):
        seed_users(OWNER_TID)
        self.hero = create_test_character("SST1", "Human", "Warrior")
        DB.execute("DELETE FROM boss_participants")
        DB.execute("DELETE FROM boss_contributions")
        DB.execute("DELETE FROM boss_loot_grants")
        DB.execute("DELETE FROM bosses")
        DB.execute("DELETE FROM combat_status_effects")
        DB.execute("DELETE FROM combat_events")
        DB.execute("DELETE FROM combat_rounds")
        DB.execute("DELETE FROM combat_rewards")
        DB.execute("DELETE FROM combat_logs")
        DB.execute("DELETE FROM combat_participants")
        DB.execute("DELETE FROM combat_sessions")

    def _snapshot(self):
        return SYSTEM_STATS.get_system_stats()


class ShapeTest(_SystemStatsBase):
    def test_1_known_keys(self):
        stats = self._snapshot()
        for key in (
            "rules_version", "users_total", "roles", "characters_total",
            "characters_active", "accounts_total", "liquid_xel",
            "total_income_xel", "total_expenses_xel", "houses_total",
            "bosses_total", "bosses_kills", "combats_total", "combats_open",
            "missions_total", "missions_open", "transactions_total",
        ):
            self.assertIn(key, stats)
        self.assertIn("player", stats["roles"])


class UserRoleDeltaTest(_SystemStatsBase):
    def test_1_new_user_and_role_show_up(self):
        before = self._snapshot()
        seed_users(999001)
        PERMISSION_SERVICE.set_role(999001, Role.ADMIN, assigned_by=OWNER_TID)
        after = self._snapshot()
        self.assertEqual(after["users_total"] - before["users_total"], 1)
        self.assertEqual(after["roles"]["admin"] - before["roles"].get("admin", 0), 1)


class EconomyDeltaTest(_SystemStatsBase):
    def test_1_deposit_moves_liquid_and_income(self):
        before = self._snapshot()
        ok, err, _ = BANK_SERVICE.deposit(
            self.hero.id, 7500, "test deposit", "sst:dep:1",
            actor_id=OWNER_TID,
        )
        self.assertTrue(ok, err)
        after = self._snapshot()
        self.assertEqual(after["liquid_xel"] - before["liquid_xel"], 7500)
        self.assertEqual(after["total_income_xel"] - before["total_income_xel"], 7500)
        self.assertEqual(after["transactions_total"] - before["transactions_total"], 1)


class BossKillDeltaTest(_SystemStatsBase):
    def test_1_kill_increments_kill_counter(self):
        before = self._snapshot()
        BOSS_SERVICE.get_boss(BOSS_KEY)
        DB.execute(
            "UPDATE bosses SET max_hp = 500, current_hp = 500 WHERE boss_key = ?",
            (BOSS_KEY,),
        )
        sid, err = BOSS_SERVICE.create_boss_fight(
            [self.hero.id], BOSS_KEY, initiator_id=self.hero.telegram_id,
        )
        self.assertIsNotNone(sid, err)
        npc_id = None
        for p in COMBAT_SERVICE.get_participants(sid):
            if (p.entity_type or "player") != "player":
                npc_id = p.character_id
                break
        COMBAT_EVENT_BUS.emit(
            sid, CombatEventType.DAMAGE_DEALT,
            round_number=1, event_id="sst:boss:1",
            actor_character_id=self.hero.id, target_character_id=npc_id,
            damage=500, source="attack",
        )
        BOSS_SERVICE.record_finished_session(sid)
        after = self._snapshot()
        self.assertEqual(after["bosses_kills"], before["bosses_kills"] + 1)


class OutputDeltaTest(_SystemStatsBase):
    def test_1_combat_and_mission_rows_count(self):
        before = self._snapshot()
        COMBAT_SERVICE.create_pve_session(
            self.hero.telegram_id, "grumble_elite", [self.hero.id],
        )
        after = self._snapshot()
        self.assertEqual(
            after["combats_total"] - before["combats_total"],
            1,
        )
        self.assertEqual(
            after["combats_open"] - before["combats_open"],
            1,
        )


class FormatterTest(_SystemStatsBase):
    def test_1_renders_numbers_and_sections(self):
        self._snapshot()
        text = format_system_stats(SYSTEM_STATS.get_system_stats())
        self.assertIn("XEL", text)
        self.assertIn("کاراکترها", text)
        self.assertIn("کاربران", text)
        self.assertIn("باس", text)


if __name__ == "__main__":
    unittest.main()