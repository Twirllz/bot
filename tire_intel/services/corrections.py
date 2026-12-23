"""Manual correction workflow for AI extraction errors.

Corrections never delete the original extracted payload or the original Telegram
message; they apply an explicit override and record an audit row.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from tire_intel.db.schema import Correction, PriceRecord, Product, Seller

_EDITABLE: dict[str, set[str]] = {
    "product": {"brand", "model", "dimensions", "tire_type", "country", "condition"},
    "seller": {
        "business_name",
        "telegram_username",
        "phone",
        "whatsapp",
        "location",
        "raw_contact",
    },
    "price_record": {"amount_minor", "currency", "price_type", "availability", "quantity"},
}


def apply_correction(
    session: Session,
    *,
    entity_type: str,
    entity_id: int,
    field: str,
    new_value: str | int | None,
    corrected_by: str = "manual",
    note: str | None = None,
) -> Correction:
    """Apply a manual correction and persist an audit record."""
    allowed = _EDITABLE.get(entity_type)
    if not allowed:
        raise ValueError(f"Unsupported entity_type: {entity_type}")
    if field not in allowed:
        raise ValueError(f"Field {field!r} is not editable for {entity_type}")

    model = {"product": Product, "seller": Seller, "price_record": PriceRecord}[entity_type]
    entity = session.get(model, entity_id)
    if entity is None:
        raise LookupError(f"{entity_type} {entity_id} not found")

    old_value = getattr(entity, field)
    if field in {"amount_minor", "quantity"} and new_value not in (None, ""):
        new_value = int(new_value)
    setattr(entity, field, new_value)

    correction = Correction(
        entity_type=entity_type,
        entity_id=entity_id,
        field=field,
        old_value=None if old_value is None else str(old_value),
        new_value=None if new_value is None else str(new_value),
        corrected_by=corrected_by,
        note=note,
    )
    session.add(correction)
    session.flush()
    return correction


def list_corrections(session: Session, *, entity_type: str | None = None, entity_id: int | None = None):
    stmt = select(Correction).order_by(Correction.created_at.desc())
    if entity_type:
        stmt = stmt.where(Correction.entity_type == entity_type)
    if entity_id is not None:
        stmt = stmt.where(Correction.entity_id == entity_id)
    return list(session.scalars(stmt))
