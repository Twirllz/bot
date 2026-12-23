"""Telegram interface for the modular extended character profile.

Registered before the generic callback handler in ``bot.py`` with a strict
``^prof_`` pattern, so no legacy callback is shadowed. Handlers only parse
context, check ownership/permissions and display service results.
"""

import json
from typing import Any, Dict, Optional

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import CallbackQueryHandler, ContextTypes, MessageHandler, filters

from handlers.security import authorize_character
from handlers.main_handlers import handle_errors
from services.permissions import Permission
from services.profile.definitions import SECTIONS
from services.profile.formatters import format_index, format_section
from services.profile.service import (
    CHARACTER_PROFILE_SERVICE,
    ProfileError,
    ProfilePermissionError,
)
from handlers.profile_keyboards import (
    profile_cancel_keyboard,
    profile_fields_keyboard,
    profile_index_keyboard,
    profile_section_keyboard,
)


def _parse_callback(data: str):
    """Return (action, payload) for a ``prof_*`` callback."""
    parts = data.split("_")
    if len(parts) < 3:
        return None, {}
    action = parts[1]
    if action == "index":
        if len(parts) < 4:
            return None, {}
        return action, {"character_id": parts[-2], "page": parts[-1]}
    if action in ("main", "new", "reset"):
        return action, {"code": "_".join(parts[2:-1]), "character_id": parts[-1]}
    if action == "v":
        if len(parts) < 5:
            return None, {}
        return action, {
            "code": "_".join(parts[2:-2]),
            "character_id": parts[-2],
            "page": parts[-1],
        }
    if action in ("edit", "del", "set"):
        if len(parts) < 6:
            return None, {}
        return action, {
            "code": "_".join(parts[2:-3]),
            "character_id": parts[-3],
            "record_id": parts[-2],
            "page": parts[-1],
        }
    return None, {}


def _can_write(user_id: int, character_id: int, code: str) -> bool:
    try:
        CHARACTER_PROFILE_SERVICE.require_write(user_id, character_id, code)
        return True
    except ProfileError:
        return False


async def _show_section(query, user_id: int, character_id: int, code: str, page: Any = 1):
    data = CHARACTER_PROFILE_SERVICE.section_data(user_id, character_id, code, page)
    markup = profile_section_keyboard(data, _can_write(user_id, character_id, code))
    await query.edit_message_text(
        format_section(data), reply_markup=markup, parse_mode="Markdown"
    )


async def _show_index(query, user_id: int, character_id: int, page: Any = 1):
    if not authorize_character(user_id, character_id, Permission.CHARACTER_VIEW_ALL):
        await query.answer("⛔ این کاراکتر متعلق به شما نیست", show_alert=True)
        return
    try:
        page = max(1, int(page))
    except (TypeError, ValueError):
        page = 1
    await query.edit_message_text(
        format_index(character_id),
        reply_markup=profile_index_keyboard(character_id, page),
        parse_mode="Markdown",
    )


@handle_errors
async def profile_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data
    action, payload = _parse_callback(data)
    if action is None:
        await query.answer("درخواست نامعتبر", show_alert=True)
        return
    await query.answer()

    user_id = query.from_user.id
    try:
        character_id = int(payload["character_id"])
    except (KeyError, TypeError, ValueError):
        await query.answer("شناسهٔ کاراکتر نامعتبر است", show_alert=True)
        return
    code = payload.get("code", "")

    if action == "main":
        await _show_index(query, user_id, character_id, 1)
        return
    if action == "index":
        await _show_index(query, user_id, character_id, payload.get("page", 1))
        return

    if action in ("v", "new", "edit", "del", "set", "reset"):
        if code not in SECTIONS:
            await query.answer("بخش نامعتبر است", show_alert=True)
            return
        if not authorize_character(user_id, character_id, Permission.CHARACTER_VIEW_ALL):
            await query.answer("⛔ این کاراکتر متعلق به شما نیست", show_alert=True)
            return

    if action == "v":
        try:
            await _show_section(query, user_id, character_id, code, payload.get("page", 1))
        except ProfileError as exc:
            await query.answer(exc.message, show_alert=True)
        return

    if action in ("edit", "del", "set"):
        try:
            record_id = int(payload["record_id"])
            page = int(payload["page"])
        except (KeyError, TypeError, ValueError):
            await query.answer("رکورد نامعتبر است", show_alert=True)
            return
        section = SECTIONS[code]
        if section.mode == "collection" and record_id > 0:
            owner = CHARACTER_PROFILE_SERVICE.record_owner(code, record_id)
            if owner != character_id:
                await query.answer("⛔ این رکورد متعلق به کاراکتر دیگری است", show_alert=True)
                return
        if not _can_write(user_id, character_id, code):
            await query.answer("⛔ اجازهٔ ویرایش ندارید", show_alert=True)
            return

        if action == "del":
            try:
                CHARACTER_PROFILE_SERVICE.delete(user_id, character_id, code, record_id)
                await _show_section(query, user_id, character_id, code, page)
            except ProfileError as exc:
                await query.answer(exc.message, show_alert=True)
            return

        if action == "edit":
            fields = SECTIONS[code].fields
            await query.edit_message_text(
                f"**{SECTIONS[code].title}** — یک فیلد را انتخاب کنید:\n\n"
                "پس از انتخاب، مقدار جدید را در پیام بعدی ارسال کنید.",
                reply_markup=profile_fields_keyboard(code, character_id, record_id, page, fields),
                parse_mode="Markdown",
            )
            return

        try:
            field_index = int(payload["page"])
            spec = tuple(SECTIONS[code].fields)[field_index]
        except (ValueError, IndexError):
            await query.answer("فیلد نامعتبر است", show_alert=True)
            return
        context.user_data["profile_edit"] = {
            "mode": "update", "code": code, "character_id": character_id,
            "record_id": record_id, "page": 1, "field": spec.key,
        }
        await query.edit_message_text(
            f"✏️ مقدار جدیدِ `{spec.display_label()}` را ارسال کنید.\n"
            "برای لغو /cancel یا دکمهٔ لغو را بزنید.",
            reply_markup=profile_cancel_keyboard(character_id, code, 1),
            parse_mode="Markdown",
        )
        return

    if action == "new":
        if not _can_write(user_id, character_id, code):
            await query.answer("⛔ اجازهٔ ویرایش ندارید", show_alert=True)
            return
        context.user_data["profile_edit"] = {
            "mode": "create", "code": code, "character_id": character_id,
            "record_id": 0, "page": 1,
        }
        await query.edit_message_text(
            "➕ فیلدها را به صورت `key=value` در خطوط جدا ارسال کنید "
            "(مثال: `name=Sharp Blade`).\n"
            "همچنین میتوانید یک آبجکت JSON بفرستید.",
            reply_markup=profile_cancel_keyboard(character_id, code, 1),
            parse_mode="Markdown",
        )
        return

    if action == "reset":
        if not _can_write(user_id, character_id, code):
            await query.answer("⛔ اجازهٔ ویرایش ندارید", show_alert=True)
            return
        try:
            removed = CHARACTER_PROFILE_SERVICE.delete_all(character_id, code)
            await query.answer(f"{removed} رکورد حذف شد")
            await _show_section(query, user_id, character_id, code, 1)
        except (ProfileError, AttributeError) as exc:
            await query.answer(str(exc), show_alert=True)


@handle_errors
async def profile_text_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    pending: Optional[Dict[str, Any]] = context.user_data.get("profile_edit")
    if not pending:
        return

    text = (update.effective_message.text or "").strip()
    if text.startswith("/cancel"):
        context.user_data.pop("profile_edit", None)
        await update.effective_message.reply_text("❌ لغو شد")
        return

    code = pending["code"]
    character_id = pending["character_id"]
    user_id = update.effective_user.id
    try:
        if pending["mode"] == "update":
            payload = {pending["field"]: text}
            CHARACTER_PROFILE_SERVICE.update(
                user_id, character_id, code, pending["record_id"], payload
            )
        else:
            payload = _parse_payload(text)
            CHARACTER_PROFILE_SERVICE.create(user_id, character_id, code, payload)
    except ProfileError as exc:
        await update.effective_message.reply_text(f"❌ {exc.message}")
        return
    except ValueError as exc:
        await update.effective_message.reply_text(f"❌ {exc}")
        return
    context.user_data.pop("profile_edit", None)
    await update.effective_message.reply_text(
        "✅ ذخیره شد",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton(
                "🔙 Section", callback_data=f"prof_v_{code}_{character_id}_{pending['page']}"
            )
        ]]),
    )


def _parse_payload(text: str) -> Dict[str, str]:
    if text.startswith("{"):
        try:
            value = json.loads(text)
            if isinstance(value, dict):
                return {str(k): str(v) for k, v in value.items()}
        except ValueError:
            pass
    payload = {}
    for line in text.splitlines():
        if "=" not in line:
            raise ValueError("هر خط باید به صورت key=value باشد")
        key, value = line.split("=", 1)
        payload[key.strip()] = value.strip()
    return payload


def register_profile_handlers(application) -> None:
    """Register scoped profile handlers before the generic callback catch-all."""
    application.add_handler(CallbackQueryHandler(profile_callback, pattern=r"^prof_"))
    application.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, profile_text_input), group=1
    )
