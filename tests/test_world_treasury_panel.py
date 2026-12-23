"""World treasury admin panel (Bank phase follow-up).

The ``world:bosses`` house minted on every boss kill is surfaced to admins as a
management view: house totals, a per-boss funding/payout ledger summary and the
latest money flows, all strictly behind ECONOMY_VIEW_ALL.

Scenarios covered:
  1. before any kill there is no treasury, so no panel
  2. a single kill produces one funding event and one payout, per-boss totals
  3. repeated kills accumulate kills / funding in the panel
  4. plain players (no ECONOMY_VIEW_ALL) see nothing
  5. boss-key extraction from reward references
  6. the Markdown formatter renders the panel for Telegram
"""

import unittest

from tests.helpers import setup_isolated_db, seed_users, create_test_character

setup_isolated_db("world_treasury")

from config.game_config import NPC_TEMPLATES  # noqa: E402
from database.database import DB  # noqa: E402
from services.combat_event_bus import COMBAT_EVENT_BUS, CombatEventType  # noqa: E402
from services.combat_service import COMBAT_SERVICE  # noqa: E402
from services.boss_service import BOSS_SERVICE  # noqa: E402
from services.bank_service import (  # noqa: E402
    BANK_SERVICE, WORLD_BOSS_TREASURY, format_world_treasury_panel,
)
from services.permissions import PERMISSION_SERVICE, Role  # noqa: E402


ADMIN_TID = 70001
OWNER_TID = 1
BOSS_KEY = "grumble_elite"
PRIZE_XEL = int(NPC_TEMPLATES[BOSS_KEY]["boss"]["reward_pool_xel"])


class _TreasuryPanelBase(unittest.TestCase):
    _EVENT = 0

    def setUp(self):
        seed_users(OWNER_TID, ADMIN_TID)
        PERMISSION_SERVICE.set_role(ADMIN_TID, Role.ADMIN, assigned_by=1)
        self.hero1 = create_test_character("WTH1", "Human", "Warrior")
        self.hero2 = create_test_character("WTH2", "Human", "Warrior")
        self.hero1_tid = self.hero1.telegram_id
        self._wipe_treasury()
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
        DB.execute("DELETE FROM mission_participant_objectives")
        DB.execute("DELETE FROM mission_contributions")
        DB.execute("DELETE FROM mission_cycle_completions")
        DB.execute("DELETE FROM mission_objectives")
        DB.execute("DELETE FROM mission_participants")
        DB.execute("DELETE FROM mission_rewards")
        DB.execute("DELETE FROM missions")
        DB.execute("DELETE FROM transactions")

    def _wipe_treasury(self):
        """Remove the world:bosses reward house and its account tree so the
        module is self-contained even when an earlier test module (e.g.
        test_boss_bank_rewards) already funded it in the shared process."""
        row = DB.fetchone(
            "SELECT id, character_id, account_id FROM bank_house_accounts "
            "WHERE house_id = ?",
            (WORLD_BOSS_TREASURY,),
        )
        if row is None:
            return
        _, char_id, account_id = row["id"], row["character_id"], row["account_id"]
        DB.execute("DELETE FROM account_holds WHERE account_id = ?", (account_id,))
        DB.execute("DELETE FROM ledger_entries WHERE account_id = ?", (account_id,))
        DB.execute(
            "DELETE FROM transactions WHERE from_account_id = ? OR to_account_id = ?",
            (account_id, account_id),
        )
        DB.execute("DELETE FROM bank_house_accounts WHERE house_id = ?", (WORLD_BOSS_TREASURY,))
        DB.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
        DB.execute("DELETE FROM characters WHERE id = ?", (char_id,))

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def _seed_boss(self, max_hp=1000):
        BOSS_SERVICE.get_boss(BOSS_KEY)
        DB.execute(
            "UPDATE bosses SET max_hp = ?, current_hp = ? WHERE boss_key = ?",
            (max_hp, max_hp, BOSS_KEY),
        )
        return BOSS_SERVICE.get_boss(BOSS_KEY)

    def _kill_single(self, max_hp=1000):
        self._seed_boss(max_hp)
        sid, err = BOSS_SERVICE.create_boss_fight(
            [self.hero1.id], BOSS_KEY, initiator_id=self.hero1_tid,
        )
        self.assertIsNotNone(sid, err)
        npc_id = None
        for p in COMBAT_SERVICE.get_participants(sid):
            if (p.entity_type or "player") != "player":
                npc_id = p.character_id
                break
        COMBAT_EVENT_BUS.emit(
            sid, CombatEventType.DAMAGE_DEALT,
            round_number=1, event_id="t:{0}".format(self._event_seq()),
            actor_character_id=self.hero1.id, target_character_id=npc_id,
            damage=max_hp, source="attack",
        )
        BOSS_SERVICE.record_finished_session(sid)

    @staticmethod
    def _event_seq():
        _TreasuryPanelBase._EVENT += 1
        return _TreasuryPanelBase._EVENT

    def _panel(self):
        return BANK_SERVICE.get_world_treasury_panel(viewer_id=ADMIN_TID)


class EmptyTreasuryTest(_TreasuryPanelBase):
    """Runs first in the module: pristine DB, no treasury has ever been funded."""

    def test_1_no_house_no_panel(self):
        self.assertIsNone(BANK_SERVICE.get_house(WORLD_BOSS_TREASURY, viewer_id=ADMIN_TID))
        self.assertIsNone(self._panel())


class PermissionTest(_TreasuryPanelBase):
    def test_1_plain_player_sees_nothing(self):
        self._kill_single()
        self.assertIsNotNone(self._panel(), "admin sees the funded treasury")
        self.assertIsNone(
            BANK_SERVICE.get_world_treasury_panel(viewer_id=self.hero1_tid),
            "player without ECONOMY_VIEW_ALL gets no panel",
        )


class PanelContentTest(_TreasuryPanelBase):
    def test_1_single_kill_fills_panel(self):
        self._kill_single()
        panel = self._panel()
        self.assertIsNotNone(panel)
        house = panel["house"]
        self.assertEqual(house["house_id"], "world:bosses")
        self.assertEqual(int(house["total_income"]), PRIZE_XEL)
        self.assertEqual(int(house["total_expenses"]), PRIZE_XEL)
        self.assertEqual(panel["by_boss"], [
            {"boss_key": BOSS_KEY, "kills": 1, "funded": PRIZE_XEL, "paid_out": PRIZE_XEL},
        ])
        self.assertEqual(len(panel["funding"]), 1)
        self.assertNotEqual(panel["funding"][0]["reference_id"], None)
        self.assertEqual(len(panel["payouts"]), 1)
        self.assertEqual(panel["payouts"][0]["receiver"], self.hero1.name)

    def test_2_repeat_kills_accumulate(self):
        self._kill_single()
        ok, msg = BOSS_SERVICE.spawn(BOSS_KEY, OWNER_TID)
        self.assertTrue(ok, msg)
        self._kill_single()
        panel = self._panel()
        self.assertEqual(panel["by_boss"], [
            {"boss_key": BOSS_KEY, "kills": 2, "funded": 2 * PRIZE_XEL, "paid_out": 2 * PRIZE_XEL},
        ])
        self.assertEqual(len(panel["funding"]), 2)
        self.assertEqual(len(panel["payouts"]), 2)


class ReferenceParsingTest(_TreasuryPanelBase):
    def test_1_boss_key_extraction(self):
        parse = BANK_SERVICE._boss_key_from_ref
        self.assertEqual(parse("boss:storm_warden:1:3:fund"), "storm_warden")
        self.assertEqual(parse("boss:grumble_elite:4:77"), "grumble_elite")
        self.assertIsNone(parse(None))
        self.assertIsNone(parse("transfer_sent:something"))
        self.assertEqual(WORLD_BOSS_TREASURY, "world:bosses")


class TextFormatTest(_TreasuryPanelBase):
    def test_1_formatter_renders_panel(self):
        self._kill_single()
        text = format_world_treasury_panel(self._panel())
        self.assertIn("world:bosses", text)
        self.assertIn(BOSS_KEY, text)
        self.assertIn(self.hero1.name, text)
        self.assertIn("XEL", text)
        self.assertIn("کشتار", text)


if __name__ == "__main__":
    unittest.main()