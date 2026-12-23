import os
from dataclasses import dataclass
from pathlib import Path
from typing import Set, Optional


def _load_dotenv(path: Path = None):
    """Load env vars from .env file if it exists (no external dependency)."""
    env_file = path or Path(__file__).resolve().parent.parent / ".env"
    if not env_file.exists():
        return
    with open(env_file, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key, value = key.strip(), value.strip()
            if value.startswith('"') and value.endswith('"'):
                value = value[1:-1]
            os.environ.setdefault(key, value)


_load_dotenv()


@dataclass
class Config:
    BOT_TOKEN: str
    OWNER_IDS: Set[int]
    ADMIN_IDS: Set[int]
    GM_IDS: Set[int]
    CASINO_SERVICE_IDS: Set[int]
    CURRENCY_NAME: str
    CURRENCY_SYMBOL: str
    DATABASE_PATH: Path
    LOG_LEVEL: str
    DEFAULT_LANGUAGE: str
    MAX_CHARACTERS_PER_USER: int
    COMBAT_LOG_RETENTION_DAYS: int
    TRANSACTION_LOG_RETENTION_DAYS: int
    # Local HTTP Bank API (Bank API -> Casino/Poker phase). Serves the Bank API
    # to local services (exelia-casino, later World/Nexus) over 127.0.0.1.
    #
    # Security model: EXELIA_BANK_API_TOKEN authenticates the transport, but it
    # never grants OWNER powers. The token's identity is EXELIA_BANK_API_OPERATOR
    # _TELEGRAM_ID - a service account (Role.CASINO, see services.permissions)
    # that may only reach the methods listed in EXELIA_BANK_API_SCOPES and only
    # settle/reward the house in EXELIA_BANK_API_HOUSE_ID.
    BANK_API_HOST: str
    BANK_API_PORT: int
    BANK_API_TOKEN: str
    BANK_API_OPERATOR_TELEGRAM_ID: Optional[int]
    BANK_API_SCOPES: str
    BANK_API_HOUSE_ID: str


def load_config() -> Config:
    token = os.getenv("EXELIA_BOT_TOKEN")
    if not token:
        raise RuntimeError("EXELIA_BOT_TOKEN environment variable not set")

    owner_ids_str = os.getenv("EXELIA_OWNER_IDS", "")
    owner_ids = {int(x.strip()) for x in owner_ids_str.split(",") if x.strip()}

    admin_ids_str = os.getenv("EXELIA_ADMIN_IDS", "")
    admin_ids = {int(x.strip()) for x in admin_ids_str.split(",") if x.strip()}

    gm_ids_str = os.getenv("EXELIA_GM_IDS", "")
    gm_ids = {int(x.strip()) for x in gm_ids_str.split(",") if x.strip()}

    casino_ids_str = os.getenv("EXELIA_CASINO_SERVICE_IDS", "")
    casino_ids = {int(x.strip()) for x in casino_ids_str.split(",") if x.strip()}

    data_dir = Path("data")
    data_dir.mkdir(exist_ok=True)
    db_path = Path(os.getenv("EXELIA_DATABASE_PATH", str(data_dir / "exelia.db")))
    db_path.parent.mkdir(parents=True, exist_ok=True)

    operator_str = os.getenv("EXELIA_BANK_API_OPERATOR_TELEGRAM_ID", "")
    operator_id = int(operator_str.strip()) if operator_str.strip() else None

    return Config(
        BOT_TOKEN=token,
        OWNER_IDS=owner_ids,
        ADMIN_IDS=admin_ids,
        GM_IDS=gm_ids,
        CASINO_SERVICE_IDS=casino_ids,
        CURRENCY_NAME="XEL",
        CURRENCY_SYMBOL="💰",
        DATABASE_PATH=db_path,
        LOG_LEVEL=os.getenv("EXELIA_LOG_LEVEL", "INFO"),
        DEFAULT_LANGUAGE="fa",
        MAX_CHARACTERS_PER_USER=3,
        COMBAT_LOG_RETENTION_DAYS=90,
        TRANSACTION_LOG_RETENTION_DAYS=365,
        BANK_API_HOST=os.getenv("EXELIA_BANK_API_HOST", "127.0.0.1"),
        BANK_API_PORT=int(os.getenv("EXELIA_BANK_API_PORT", "8700")),
        BANK_API_TOKEN=os.getenv("EXELIA_BANK_API_TOKEN", ""),
        BANK_API_OPERATOR_TELEGRAM_ID=operator_id,
        BANK_API_SCOPES=os.getenv(
            "EXELIA_BANK_API_SCOPES",
            "resolve,balance,held,list_holds,buy,refund,settle,house_balance,payout",
        ),
        BANK_API_HOUSE_ID=os.getenv("EXELIA_BANK_API_HOUSE_ID", "casino:poker"),
    )


CONFIG = load_config()


def reload_config() -> Config:
    """Re-read the environment and update the CONFIG singleton in place.

    Every module imports `CONFIG` at import time, so a plain reassignment would
    leave stale references behind. Mutating the existing object keeps all
    importers consistent. Used at server boot (roll-role binding regardless of
    module import order) and by tests that reconfigure between runs.
    """
    fresh = load_config()
    for field, value in fresh.__dict__.items():
        setattr(CONFIG, field, value)
    return CONFIG