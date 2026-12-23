"""Handlers package.

Lazy re-exports (PEP 562) only: importing ``handlers.security`` must NOT pull in
``handlers.main_handlers`` / ``handlers.keyboards`` (and therefore `telegram`),
so telegram-free code paths (tests, schedulers) stay decoupled from the bot SDK.
"""
import importlib

_LAZY_EXPORTS = {
    "start": ("handlers.main_handlers", "start"),
    "button_handler": ("handlers.main_handlers", "button_handler"),
    "main_menu_keyboard": ("handlers.keyboards", "main_menu_keyboard"),
    "profile_keyboard": ("handlers.keyboards", "profile_keyboard"),
    "character_creation_keyboard": ("handlers.keyboards", "character_creation_keyboard"),
    "specialization_keyboard": ("handlers.keyboards", "specialization_keyboard"),
    "combat_menu_keyboard": ("handlers.keyboards", "combat_menu_keyboard"),
    "bank_keyboard": ("handlers.keyboards", "bank_keyboard"),
    "inventory_keyboard": ("handlers.keyboards", "inventory_keyboard"),
    "skills_keyboard": ("handlers.keyboards", "skills_keyboard"),
    "missions_keyboard": ("handlers.keyboards", "missions_keyboard"),
    "shops_keyboard": ("handlers.keyboards", "shops_keyboard"),
    "shop_keyboard": ("handlers.keyboards", "shop_keyboard"),
    "shop_buy_keyboard": ("handlers.keyboards", "shop_buy_keyboard"),
    "world_keyboard": ("handlers.keyboards", "world_keyboard"),
    "gm_panel_keyboard": ("handlers.keyboards", "gm_panel_keyboard"),
    "admin_panel_keyboard": ("handlers.keyboards", "admin_panel_keyboard"),
    "confirm_keyboard": ("handlers.keyboards", "confirm_keyboard"),
    "pagination_keyboard": ("handlers.keyboards", "pagination_keyboard"),
}

__all__ = list(_LAZY_EXPORTS.keys())


def __getattr__(name):
    spec = _LAZY_EXPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module 'handlers' has no attribute {name!r}")
    module_name, attr = spec
    module = importlib.import_module(module_name)
    value = getattr(module, attr)
    globals()[name] = value
    return value