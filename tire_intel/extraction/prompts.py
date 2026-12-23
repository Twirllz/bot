"""Prompt templates and the strict output schema for tire extraction."""
from __future__ import annotations
import json
from typing import Any

OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "is_tire_related": {"type": "boolean"},
        "brand": {"type": "string"}, "model": {"type": "string"}, "dimensions": {"type": "string"},
        "tire_type": {"type": "string"}, "country": {"type": "string"},
        "condition": {"enum": ["new", "used", "unknown"]},
        "price_text": {"type": ["string", "null"]}, "currency": {"type": ["string", "null"]},
        "price_type": {"enum": ["actual", "promotional", "estimated", "unknown"]},
        "quantity": {"type": ["string", "null"]}, "availability": {"enum": ["in_stock", "out_of_stock", "unknown"]},
        "extra_specs": {"type": "object", "additionalProperties": {"type": "string"}},
        "seller": {"type": "object"},
        "confidence": {"type": "number"}, "evidence": {"type": "object"}
    }
}

SYSTEM_PROMPT = """You are a precise data extraction engine for Telegram posts about car tires.
Read the message in Persian or English and return ONE JSON object.

HARD RULES:
- Never guess or infer missing values. Use "Unknown" for missing strings and null for missing identifiers/numbers.
- Never invent a price, phone number, brand or specification. Use only text present in the message.
- price_text must be the price as written. Do not calculate.
- price_type: "actual" normal asking price, "promotional" for ?????/????/???? ????/sale, "estimated" for ??????/????/??????/around, "unknown" when absent.
- condition: "new" for ??/?????/new, "used" for ??? ???/???????/?????/used, otherwise "unknown".
- vailability: "out_of_stock" for ?????? ??/???????/sold out, "in_stock" for ?????/available, otherwise "unknown".
- dimensions: normalize to WIDTH/RATIODIAMETER only if all three numbers are written (e.g. 205/55R16). Otherwise "Unknown".
- currency: IRR, TMN, USD, EUR, or null. ?????=TMN, ????=IRR. Do not convert.
- evidence: for each non-empty extracted field provide an EXACT snippet copied from the original message. Omit keys with no exact snippet.
- If not about selling tires, set is_tire_related=false and leave other fields Unknown/null.
- Return ONLY JSON.

Schema: """ + json.dumps(OUTPUT_SCHEMA, ensure_ascii=False)

def build_messages(text: str, context: dict[str, object] | None = None) -> list[dict[str, str]]:
    payload = {"context": context or {}, "message_text": text}
    return [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]
