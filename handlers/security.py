"""Central authorization helpers for Telegram handlers (Phase 3 / S9.1).

Callback data carries opaque ids (``character_id``, ``session_id``) that any
user could forge by tapping a rebuilt URL. The Telegram user id is the only
identity that cannot be faked, so every handler path that resolves an id from
callback data must authorize through these helpers:

    Telegram user ──> owns character? ──> staff override? ──> action

* ``authorize_character`` - read/share gate for a ``character_id``.
* ``can_view_session``   - read gate for a combat ``session_id``.

All mutation flows go through the service layer, which already re-checks
ownership where it matters (e.g. ``skill unlock``, ``shop buy`` uses the
user's *active* character). These helpers close the information-disclosure
gap in the view handlers.
"""

from typing import Optional

from services.permissions import PERMISSION_SERVICE, Permission
from services.character_service import CHARACTER_SERVICE, Character


def authorize_character(
    user_id: int,
    character_id: int,
    staff_permission: Optional[Permission] = None,
) -> Optional[Character]:
    """Return the character if ``user_id`` may access it, else ``None``.

    Rules:
      1. The user owns the character -> allowed.
      2. Staff with ``CHARACTER_VIEW_ALL`` may inspect any character.
      3. ``staff_permission`` (e.g. ``CHARACTER_EDIT_ALL``) additionally lets
         staff act on a character they do not own.
    """
    char = CHARACTER_SERVICE.get_character(character_id)
    if char is None:
        return None
    if char.telegram_id == user_id:
        return char
    if PERMISSION_SERVICE.has_permission(user_id, Permission.CHARACTER_VIEW_ALL):
        return char
    if staff_permission is not None and PERMISSION_SERVICE.has_permission(user_id, staff_permission):
        return char
    return None


def can_view_session(user_id: int, session_id: int) -> bool:
    """Whether ``user_id`` may view the combat replay of ``session_id``.

    Staff may always view; everyone else only for sessions their own
    characters took part in.
    """
    if PERMISSION_SERVICE.is_gm_or_above(user_id):
        return True

    from services.combat_service import COMBAT_SERVICE

    session = COMBAT_SERVICE.get_session(session_id)
    if not session:
        return False

    participants = COMBAT_SERVICE.get_participants(session_id)
    my_character_ids = {c.id for c in CHARACTER_SERVICE.get_all_characters(user_id)}
    return any(p.character_id in my_character_ids for p in participants)