"""Inline keyboards for the modular extended profile.

All profile callbacks use the ``prof_`` namespace and are parsed from the
right, so section codes and field names may contain underscores. The legacy
``profile_<id>`` callback stays untouched for backward compatibility.
"""

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from services.profile.definitions import SECTION_ORDER, SECTIONS


INDEX_PAGE_SIZE = 12


def profile_entry_keyboard(character_id: int) -> InlineKeyboardMarkup:
    """One extra button added to the legacy profile menu."""
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("🧩 Extended Profile", callback_data=f"prof_main_{character_id}")
    ]])


def profile_index_keyboard(character_id: int, page: int = 1) -> InlineKeyboardMarkup:
    total_pages = max(1, (len(SECTION_ORDER) + INDEX_PAGE_SIZE - 1) // INDEX_PAGE_SIZE)
    page = max(1, min(page, total_pages))
    chunk = SECTION_ORDER[(page - 1) * INDEX_PAGE_SIZE:page * INDEX_PAGE_SIZE]
    keyboard = []
    for i in range(0, len(chunk), 2):
        row = []
        for code in chunk[i:i + 2]:
            row.append(InlineKeyboardButton(
                SECTIONS[code].title, callback_data=f"prof_v_{code}_{character_id}_1"
            ))
        keyboard.append(row)

    nav = []
    if page > 1:
        nav.append(InlineKeyboardButton("◀️", callback_data=f"prof_index_{character_id}_{page - 1}"))
    nav.append(InlineKeyboardButton(f"{page}/{total_pages}", callback_data="noop"))
    if page < total_pages:
        nav.append(InlineKeyboardButton("▶️", callback_data=f"prof_index_{character_id}_{page + 1}"))
    if nav:
        keyboard.append(nav)
    keyboard.append([
        InlineKeyboardButton("🔙 Profile", callback_data=f"profile_{character_id}"),
        InlineKeyboardButton("🏠 Main Menu", callback_data="main_menu"),
    ])
    return InlineKeyboardMarkup(keyboard)


def profile_section_keyboard(data: dict, can_write: bool) -> InlineKeyboardMarkup:
    code = data["code"]
    character_id = data["character_id"]
    page = data.get("page", 1)
    total_pages = data.get("total_pages", 1)
    mode = data.get("mode")

    keyboard = []
    nav = []
    if page > 1:
        nav.append(InlineKeyboardButton(
            "◀️", callback_data=f"prof_v_{code}_{character_id}_{page - 1}"
        ))
    nav.append(InlineKeyboardButton(f"{page}/{total_pages}", callback_data="noop"))
    if page < total_pages:
        nav.append(InlineKeyboardButton(
            "▶️", callback_data=f"prof_v_{code}_{character_id}_{page + 1}"
        ))
    if nav:
        keyboard.append(nav)

    if can_write and mode == "collection":
        keyboard.append([
            InlineKeyboardButton(
                "➕ New", callback_data=f"prof_new_{code}_{character_id}"
            )
        ])
        for record in data.get("records", []):
            record_id = record.get("id")
            if record_id is None:
                continue
            keyboard.append([
                InlineKeyboardButton(
                    "✏️ Edit", callback_data=f"prof_edit_{code}_{character_id}_{record_id}_{page}"
                ),
                InlineKeyboardButton(
                    "🗑 Delete", callback_data=f"prof_del_{code}_{character_id}_{record_id}_{page}"
                ),
            ])
    if can_write and mode == "single":
        keyboard.append([
            InlineKeyboardButton(
                "✏️ Edit", callback_data=f"prof_edit_{code}_{character_id}_0_1"
            )
        ])

    keyboard.append([
        InlineKeyboardButton("🔙 Sections", callback_data=f"prof_main_{character_id}"),
        InlineKeyboardButton("👤 Profile", callback_data=f"profile_{character_id}"),
    ])
    return InlineKeyboardMarkup(keyboard)


def profile_fields_keyboard(code: str, character_id: int, record_id: int,
                            page: int, fields) -> InlineKeyboardMarkup:
    section = SECTIONS[code]
    keyboard = []
    specs = list(fields)
    for index in range(0, len(specs), 2):
        row = []
        for field_index in range(index, min(index + 2, len(specs))):
            spec = specs[field_index]
            label = spec.display_label() if hasattr(spec, "display_label") else str(spec).title()
            row.append(InlineKeyboardButton(
                f"✏️ {label}",
                callback_data=f"prof_set_{code}_{character_id}_{record_id}_{field_index}",
            ))
        keyboard.append(row)
    keyboard.append([
        InlineKeyboardButton(
            "🔙 Back", callback_data=f"prof_v_{code}_{character_id}_{page}"
        )
    ])
    if section.mode == "single" and code not in ("system",):
        keyboard[-1].append(
            InlineKeyboardButton("🗑 Reset", callback_data=f"prof_reset_{code}_{character_id}")
        )
    return InlineKeyboardMarkup(keyboard)


def profile_cancel_keyboard(character_id: int, code: str, page: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("❌ Cancel", callback_data=f"prof_v_{code}_{character_id}_{page}")
    ]])
