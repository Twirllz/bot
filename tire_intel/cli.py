"""Command-line entry points for the tire intelligence subsystem.

Examples:
  py -3 -m tire_intel.cli init-db
  py -3 -m tire_intel.cli collect --once
  py -3 -m tire_intel.cli collect --backfill
  py -3 -m tire_intel.cli process-pending
  py -3 -m tire_intel.cli report --date 2026-12-09
  py -3 -m tire_intel.cli api --host 127.0.0.1 --port 8000
"""

from __future__ import annotations

import argparse
import asyncio
import json

from tire_intel.config import get_settings
from tire_intel.db.engine import get_session_factory, init_db
from tire_intel.extraction import ListingExtractor, build_llm
from tire_intel.services.ingestion import IngestionService
from tire_intel.services.reports import generate_and_store_report
from tire_intel.utils import configure_logging


def _build_ingestion() -> IngestionService:
    settings = get_settings()
    configure_logging(settings.log_level)
    init_db()
    extractor = ListingExtractor(build_llm(settings), settings=settings)
    return IngestionService(get_session_factory(), extractor, settings=settings)


def cmd_init_db(_: argparse.Namespace) -> None:
    init_db()
    print("Database initialized.")


def cmd_collect(args: argparse.Namespace) -> None:
    from tire_intel.collector import ChannelCollector
    from tire_intel.collector.telethon_source import TelethonMessageSource

    settings = get_settings()
    ingestion = _build_ingestion()
    source = TelethonMessageSource(
        api_id=settings.telegram_api_id or 0,
        api_hash=settings.telegram_api_hash,
        session_path=settings.session_path,
        phone=settings.telegram_phone,
    )
    collector = ChannelCollector(source, ingestion, settings=settings)

    async def run() -> None:
        if args.once or args.backfill:
            await source.connect()
            try:
                results = await collector.run_once(backfill=args.backfill)
            finally:
                await source.close()
            payload = [
                {
                    "channel": r.channel,
                    "collected": r.collected,
                    "processed": len(r.processed),
                }
                for r in results
            ]
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return
        await collector.run_forever()

    asyncio.run(run())


def cmd_process_pending(args: argparse.Namespace) -> None:
    ingestion = _build_ingestion()

    async def run() -> None:
        results = await ingestion.reprocess_pending(limit=args.limit)
        print(json.dumps([r.__dict__ for r in results], ensure_ascii=False, indent=2, default=str))

    asyncio.run(run())


def cmd_report(args: argparse.Namespace) -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    init_db()
    with get_session_factory()() as session:
        run = generate_and_store_report(session, output_dir=settings.report_dir, report_date=args.date)
        session.commit()
        print(json.dumps({"csv": run.csv_path, "xlsx": run.xlsx_path, "summary": run.summary}, ensure_ascii=False, indent=2))


def cmd_api(args: argparse.Namespace) -> None:
    import uvicorn

    uvicorn.run("tire_intel.api.app:app", host=args.host, port=args.port, reload=False)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="tire-intel")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init-db")
    p.set_defaults(func=cmd_init_db)

    p = sub.add_parser("collect")
    p.add_argument("--once", action="store_true", help="Poll configured channels once")
    p.add_argument("--backfill", action="store_true", help="Fetch historical messages")
    p.set_defaults(func=cmd_collect)

    p = sub.add_parser("process-pending")
    p.add_argument("--limit", type=int, default=100)
    p.set_defaults(func=cmd_process_pending)

    p = sub.add_parser("report")
    p.add_argument("--date", default=None, help="YYYY-MM-DD (UTC), default today")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("api")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.set_defaults(func=cmd_api)

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
