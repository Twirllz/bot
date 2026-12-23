# Tire Price Intelligence (`tire_intel`)

A standalone, modular subsystem for monitoring Telegram tire-sale channels, extracting structured listings with an LLM, storing price history, and exposing search/analytics via API and dashboard.

It lives alongside the existing Exelia bot but does **not** import or modify it.

## What it does

- **Collection**: polls authorized Telegram channels (Telethon user session), stores raw messages, dedupes by `(channel, message_id)` and content hash.
- **Extraction**: relevance prefilter → OpenAI-compatible JSON extraction → deterministic validation/normalization → confidence/needs-review routing.
- **Sellers**: merges seller profiles only by exact identifiers (Telegram username/ID, normalized phone/WhatsApp). Similar names are never auto-merged.
- **Products/prices**: canonical product signature (brand/model/dimensions/type/country/condition). Price records are append-only and every price keeps its source message link.
- **Analytics**: latest price, cheapest offers, average/min/max, per-seller comparison, anomaly flags, stale/no-longer-available detection.
- **Reports**: daily CSV + XLSX (`new products`, `updated prices`, `cheapest sellers`, `new sellers`, `price changes`, `no longer available`).
- **Interfaces**: FastAPI (`tire_intel/api/app.py`) and Streamlit dashboard (`tire_intel/dashboard/app.py`).

## Layout

```text
tire_intel/
  config.py                 # TIRE_* env config
  domain/                   # Pydantic contracts + enums
  normalization/            # Persian text, prices, phones, tire specs
  collector/                # MessageSource protocol + Telethon source
  extraction/               # heuristic prefilter, prompts, LLM backends, validator
  db/                       # SQLAlchemy schema, engine, repositories
  services/                 # ingestion, price intelligence, corrections, reports
  api/                      # FastAPI app
  dashboard/                # Streamlit app
  cli.py                    # init-db / collect / process-pending / report / api
```

## Setup

```powershell
py -3 -m pip install -r tire_intel/requirements.txt
Copy-Item tire_intel/.env.example tire_intel/.env  # then edit values
py -3 -m tire_intel.cli init-db
```

Use PostgreSQL in production:

```env
TIRE_DATABASE_URL=postgresql+psycopg://user:pass@localhost:5432/tire_intel
```

## Run

```powershell
# collect once (requires Telegram API credentials + authorized account)
py -3 -m tire_intel.cli collect --once

# historical backfill
py -3 -m tire_intel.cli collect --backfill

# retry pending/failed extraction rows
py -3 -m tire_intel.cli process-pending --limit 100

# daily report (CSV + XLSX)
py -3 -m tire_intel.cli report --date 2026-12-09

# API
py -3 -m tire_intel.cli api --host 127.0.0.1 --port 8000

# Dashboard
py -3 -m streamlit run tire_intel/dashboard/app.py
```

## LLM backends

- `openai-compatible` (default): OpenAI / Azure-compatible / vLLM / Ollama OpenAI endpoint (`TIRE_LLM_BASE_URL`, `TIRE_OPENAI_API_KEY`, `TIRE_LLM_MODEL`).
- `ollama`: local OpenAI-compatible endpoint.
- `heuristic`: offline deterministic extractor (no API key; lower accuracy, useful for tests/dev).

The extractor always keeps the original message and stores raw AI output + evidence + confidence. Missing fields are stored as `Unknown`/`null`; prices/phones/specs are not invented.

## Safety / correctness rules

- Only process channels the configured Telegram account is authorized to access; respect FloodWait/rate limits.
- Original Telegram message is preserved (`tire_raw_messages.text/raw_json/url`).
- Every price record references its source message.
- Actual/promotional/estimated prices are distinguished (`price_type`).
- IRR/TMN are not auto-converted; comparisons require same currency and identical product signature.
- Manual corrections are stored as audit rows (`tire_corrections`).

## Limitations

- Text-first extraction (images/OCR not implemented; media posts may need review).
- Seller identity is conservative: exact identifiers only, so duplicates are possible when no identifier exists.
- LLM output can be wrong on noisy posts; low-confidence/conflicting rows are marked `needs_review`.
- Telegram timestamps are treated as source of truth; Persian date text is not parsed as authoritative.
- No automatic cross-currency normalization and no automatic purchase workflow.

## Tests

```powershell
$env:PYTHONIOENCODING='utf-8'
py -3 -m unittest discover -s tire_intel/tests -p "test_*.py" -v
```
