"""Multi-type characters: permissions, persistence, migration and skill access."""

import unittest

from tests.helpers import setup_isolated_db, create_test_character

setup_isolated_db("character_types")

from config.game_config import Specialization as S, type_labels
from database.database import DB
from services.character_service import CHARACTER_SERVICE as CS
from services.skill_service import SKILL_SERVICE
from services.admin_user_service import ADMIN_USERS, format_admin_character_detail

OWNER, PLAYER = 1, 555


def _migrate():
    with DB.transaction() as conn:
        DB._migrate_character_types(conn.cursor())


class CharacterTypesTest(unittest.TestCase):
    def _char(self, name):
        return create_test_character(name, spec="Unassigned")

    def test_new_character_has_no_type(self):
        self.assertEqual(self._char("A").types, [])

    def test_only_admin_or_owner_can_change(self):
        c = self._char("B")
        self.assertFalse(CS.add_type(c.id, S.WARRIOR, PLAYER)[0])
        self.assertFalse(CS.add_type(c.id, S.WARRIOR, c.telegram_id)[0])
        self.assertTrue(CS.add_type(c.id, S.WARRIOR, OWNER)[0])
        self.assertFalse(CS.remove_type(c.id, S.WARRIOR, c.telegram_id)[0])

    def test_every_type_can_be_assigned(self):
        c = self._char("G")
        for spec in S:
            if spec != S.UNASSIGNED:
                self.assertTrue(CS.add_type(c.id, spec, OWNER)[0], spec)

    def test_multiple_types_add_and_remove(self):
        c = self._char("C")
        CS.add_type(c.id, S.WARRIOR, OWNER)
        CS.add_type(c.id, S.HEALER, OWNER)
        self.assertEqual(CS.get_character(c.id).types, [S.WARRIOR, S.HEALER])
        self.assertFalse(CS.add_type(c.id, S.HEALER, OWNER)[0])
        available = {s.specialization_id for s in SKILL_SERVICE.get_available_skills(c.id)}
        owned = {s.skill.specialization_id for s in SKILL_SERVICE.get_character_skills(c.id)}
        self.assertTrue({"Warrior", "Healer"} <= (available | owned))
        self.assertTrue(CS.remove_type(c.id, S.WARRIOR, OWNER)[0])
        reloaded = CS.get_character(c.id)
        self.assertEqual(reloaded.types, [S.HEALER])
        self.assertEqual(reloaded.specialization, S.HEALER)
        CS.remove_type(c.id, S.HEALER, OWNER)
        self.assertEqual(CS.get_character(c.id).specialization, S.UNASSIGNED)

    def test_stale_object_write_keeps_types(self):
        stale = self._char("D")
        CS.add_type(stale.id, S.THINKER, OWNER)
        CS.update_character(stale)
        self.assertEqual(CS.get_character(stale.id).specialization, S.THINKER)

    def test_legacy_type_is_migrated_once(self):
        c = create_test_character("E", spec="Warrior")
        DB.execute("DELETE FROM character_types WHERE character_id = ?", (c.id,))
        DB.execute("DELETE FROM system_settings WHERE key = 'character_types_migrated'")
        _migrate()
        self.assertEqual(c.types, [S.WARRIOR])
        CS.remove_type(c.id, S.WARRIOR, OWNER)
        _migrate()
        self.assertEqual(c.types, [])

    def test_admin_views_show_all_types(self):
        c = self._char("F")
        CS.add_type(c.id, S.WARRIOR, OWNER)
        CS.add_type(c.id, S.HEALER, OWNER)
        detail = ADMIN_USERS.get_character_detail(viewer_id=OWNER, character_id=c.id)
        text = format_admin_character_detail(detail)
        self.assertIn(type_labels([S.WARRIOR, S.HEALER]), text)


if __name__ == "__main__":
    unittest.main()
