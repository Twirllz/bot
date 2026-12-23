"""Skill unlock tests. Covers the ownership fix: only the character's owner
(or an admin) may spend the character's SP on unlocking a skill."""

import unittest

from tests.helpers import setup_isolated_db, create_test_character

setup_isolated_db("skills")

from services.skill_service import SKILL_SERVICE  # noqa: E402


class SkillUnlockTest(unittest.TestCase):
    def setUp(self):
        self.char = create_test_character("SkillA", "Human", "Warrior")
        self.cid = self.char.id

    def test_unlock_own_skill(self):
        ok, msg = SKILL_SERVICE.unlock_skill(self.cid, "analyze", self.char.telegram_id)
        self.assertTrue(ok, msg)

    def test_unlock_others_skill_rejected(self):
        self.assertNotEqual(self.char.telegram_id, 999999999)
        ok, _ = SKILL_SERVICE.unlock_skill(self.cid, "analyze", 999999999)
        self.assertFalse(ok)

    def test_owner_can_unlock_others_skill(self):
        ok, msg = SKILL_SERVICE.unlock_skill(self.cid, "analyze", 1)
        self.assertTrue(ok, msg)

    def test_unlock_duplicate_rejected(self):
        ok, _ = SKILL_SERVICE.unlock_skill(self.cid, "analyze", self.char.telegram_id)
        self.assertTrue(ok)
        ok, _ = SKILL_SERVICE.unlock_skill(self.cid, "analyze", self.char.telegram_id)
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()