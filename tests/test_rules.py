"""Rules versioning tests: registry, session stamping, drift detection."""

import unittest

from tests.helpers import setup_isolated_db, create_test_character

setup_isolated_db("rules")

from config.game_config import GAME_RULES_VERSION, rules_signature  # noqa: E402
from services.rules_service import RULES_SERVICE  # noqa: E402
from services.combat_service import COMBAT_SERVICE, CombatSessionType  # noqa: E402
from database.database import DB  # noqa: E402


class RulesServiceTest(unittest.TestCase):
    def test_get_current(self):
        current = RULES_SERVICE.get_current()
        self.assertEqual(current["version"], GAME_RULES_VERSION)
        self.assertEqual(current["signature"], rules_signature())

    def test_register_current_records_row(self):
        DB.execute("DELETE FROM rules_registry")
        result = RULES_SERVICE.register_current(notes="unit-test")
        self.assertTrue(result["registered"])
        rows = RULES_SERVICE.list_registry()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["version"], GAME_RULES_VERSION)
        self.assertEqual(rows[0]["signature"], rules_signature())

    def test_register_current_is_idempotent(self):
        DB.execute("DELETE FROM rules_registry")
        RULES_SERVICE.register_current(notes="first")
        first_count = len(RULES_SERVICE.list_registry())
        result = RULES_SERVICE.register_current(notes="second")
        self.assertFalse(result["registered"])
        self.assertEqual(len(RULES_SERVICE.list_registry()), first_count)

    def test_register_current_detects_signature_drift(self):
        DB.execute("DELETE FROM rules_registry")
        DB.execute(
            "INSERT INTO rules_registry (version, signature, notes) VALUES (?, 'rules-v1:stale0000000000', 'old')",
            (GAME_RULES_VERSION,),
        )
        result = RULES_SERVICE.register_current(notes="drifted")
        self.assertTrue(result["drift"])
        self.assertEqual(result["signature"], rules_signature())
        row = DB.fetchone("SELECT signature FROM rules_registry WHERE version = ?", (GAME_RULES_VERSION,))
        self.assertEqual(row["signature"], rules_signature())

    def test_combat_session_is_stamped_with_current_rules(self):
        c1 = create_test_character("RulesA", "Human", "Warrior")
        c2 = create_test_character("RulesB", "Human", "Warrior")
        sid = COMBAT_SERVICE.create_session(
            CombatSessionType.DUEL,
            initiator_id=1,
            participants=[
                {"character_id": c1.id, "team_id": 1},
                {"character_id": c2.id, "team_id": 2},
            ],
        )
        current = RULES_SERVICE.get_current()
        session = RULES_SERVICE.session_rules(sid)
        self.assertEqual(session["rules_version"], current["version"])
        self.assertEqual(session["rules_signature"], current["signature"])
        check = RULES_SERVICE.check_session_current(sid)
        self.assertTrue(check["exists"])
        self.assertTrue(check["is_current"])

    def test_check_session_flags_outdated_session(self):
        DB.execute(
            "INSERT INTO combat_sessions (session_type, status, rules_version, rules_signature) "
            "VALUES ('duel', 'waiting', ?, 'rules-v1:stale0000000000')",
            (GAME_RULES_VERSION,),
        )
        sid = DB.fetchone("SELECT id FROM combat_sessions ORDER BY id DESC LIMIT 1")["id"]
        check = RULES_SERVICE.check_session_current(sid)
        self.assertTrue(check["exists"])
        self.assertFalse(check["is_current"])


if __name__ == "__main__":
    unittest.main()