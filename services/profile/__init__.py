"""Extended character profile services.

Importing this package does not import ``telegram``; handlers remain the only
layer that depends on python-telegram-bot.
"""

from services.profile.service import CHARACTER_PROFILE_SERVICE, CharacterProfileService
from services.profile.definitions import SECTIONS, SECTION_ORDER, SectionSpec

__all__ = [
    "CHARACTER_PROFILE_SERVICE",
    "CharacterProfileService",
    "SECTIONS",
    "SECTION_ORDER",
    "SectionSpec",
]
