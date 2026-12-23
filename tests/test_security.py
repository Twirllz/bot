"""Phase 3 / S9.1: central handler authorization helpers.

The helpers in ``handlers/security`` are the single gate between a Telegram
user and any ``character_id`` / ``session_id`` from callback data. These tests
prove that a forged id in callback data cannot be used to read someone else's
character or combat log.
"""

import unittest

from tests.helpers import (
    setup_isolated_db, seed_users, create_character, create_test_character,
)

setup_isolated_db("security")

from services.combat_service import COMBAT_SERVICE, CombatSessionType  # noqa: E402
from handlers.security import authorize_character, can_view_session  # noqa: E402


class AuthorizeCharacterTest(unittest.TestCase):
    OWNER_TID = 92001
    OTHER_TID = 92002

    @classmethod
    def setUpClass(cls):
        seed_users(cls.OWNER_TID, cls.OTHER_TID, 1)
        cls.cid = create_character(cls.OWNER_TID, "Sec_Owner").id

    def test_owner_is_authorized(self):
        char = authorize_character(self.OWNER_TID, self.cid)
        self.assertIsNotNone(char)
        self.assertEqual(char.id, self.cid)

    def test_other_player_denied(self):
        self.assertIsNone(authorize_character(self.OTHER_TID, self.cid))

    def test_staff_view_all_access(self):
        # Telegram user id 1 is the owner (EXELIA_OWNER_IDS=1).
        self.assertIsNotNone(authorize_character(1, self.cid))

    def test_nonexistent_character_returns_none(self):
        self.assertIsNone(authorize_character(self.OWNER_TID, 999999))


class CanViewSessionTest(unittest.TestCase):
    PARTICIPANT_TID = 93001
    OTHER_TID = 93002
    STAFF_TID = 1

    @classmethod
    def setUpClass(cls):
        seed_users(cls.PARTICIPANT_TID, cls.OTHER_TID, cls.STAFF_TID)
        cls.c1 = create_character(cls.PARTICIPANT_TID, "SecSess_A")
        cls.c2 = create_test_character("SecSess_B")
        cls.sid = COMBAT_SERVICE.create_session(
            CombatSessionType.DUEL,
            initiator_id=1,
            participants=[
                {"character_id": cls.c1.id, "team_id": 1},
                {"character_id": cls.c2.id, "team_id": 2},
            ],
            settings={"max_rounds": 5},
        )

    def test_participant_can_view(self):
        self.assertTrue(can_view_session(self.PARTICIPANT_TID, self.sid))

    def test_outsider_denied(self):
        self.assertFalse(can_view_session(self.OTHER_TID, self.sid))

    def test_staff_can_view(self):
        self.assertTrue(can_view_session(self.STAFF_TID, self.sid))

    def test_missing_session_denied(self):
        self.assertFalse(can_view_session(self.PARTICIPANT_TID, 999999))


if __name__ == "__main__":
    unittest.main()