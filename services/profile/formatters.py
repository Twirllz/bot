"""Pure Markdown formatters for extended profile pages.

No Telegram objects are imported here. Handlers call these functions and pass
the returned text to ``edit_message_text``. Every page is bounded well below
Telegram's 4096-character message limit.
"""

import json
from typing import Any, Dict

from services.profile.definitions import SECTION_ORDER, SECTIONS

MAX_CHARS = 3800


def _label(data: Dict[str, Any], key: str) -> str:
    labels = data.get("labels") or {}
    value = labels.get(key, key)
    if not isinstance(value, str):
        value = getattr(value, "display_label", lambda: str(value))()
    return value.replace("_", " ").title() if "_" in value and value.islower() else value


def _value(value: Any) -> str:
    if value is None or value == "":
        return "—"
    if isinstance(value, bool):
        return "✅" if value else "❌"
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False)
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).replace("`", "'").replace("*", "\\*")[:500]


def format_section(data: Dict[str, Any]) -> str:
    """Render one profile section into a bounded Markdown message."""
    lines = [f"**{data['title']}**"]
    if data.get("description"):
        lines.append(f"_{data['description']}_")
    lines.append("")

    mode = data.get("mode")
    if mode == "single":
        values = data.get("values") or {}
        if not values:
            lines.append("_(اطلاعاتی ثبت نشده است)_")
        for key, raw in values.items():
            if key.startswith("_"):
                continue
            lines.append(f"• {_label(data, key)}: {_value(raw)}")
    else:
        records = data.get("records") or []
        if not records:
            lines.append("_(اطلاعاتی ثبت نشده است)_")
        for index, record in enumerate(records, 1):
            lines.append(f"**#{index}**")
            for key, raw in record.items():
                if key.startswith("_"):
                    continue
                lines.append(f"  • {_label(data, key)}: {_value(raw)}")
            lines.append("")

    if data.get("total_pages", 1) > 1:
        lines.append(
            f"📄 {data['page']}/{data['total_pages']} — {data['total']} records"
        )

    text = "\n".join(lines)
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS - 40].rstrip() + "\n\n_(نمایش کوتاه شد)_"
    return text


def format_index(character_id: int) -> str:
    """Render the modular profile main menu text."""
    lines = [
        f"**🧩 Extended Character Profile — #{character_id}**",
        "",
        "یک بخش را انتخاب کنید:",
        "",
    ]
    for code in SECTION_ORDER:
        section = SECTIONS[code]
        lines.append(f"• {section.title}")
    text = "\n".join(lines)
    return text[:MAX_CHARS]
