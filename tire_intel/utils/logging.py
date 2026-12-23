"""Logging setup with redaction of API keys and sensitive numbers."""
from __future__ import annotations
import logging, os, re

_SECRET_NAMES = ("TIRE_OPENAI_API_KEY", "TIRE_LLM_API_KEY", "OPENAI_API_KEY")
_KEY_PATTERN = re.compile(r"(sk-[A-Za-z0-9_\-]{12,}|Bearer\s+[A-Za-z0-9_\-.]{12,})")
_PHONE_PATTERN = re.compile(r"(\+?98\d{8,12}|\+?\d{11,14})")

class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        for name in _SECRET_NAMES:
            value = os.getenv(name)
            if value and len(value) >= 6:
                message = message.replace(value, "***REDACTED***")
        message = _KEY_PATTERN.sub("***REDACTED***", message)
        message = _PHONE_PATTERN.sub("***PHONE***", message)
        if message != record.msg and isinstance(record.msg, str):
            record.msg = message
            record.args = ()
        return True

def configure_logging(level: str = "INFO") -> None:
    logger = logging.getLogger("tire_intel")
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    if not any(isinstance(handler, logging.StreamHandler) for handler in logger.handlers):
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%Y-%m-%dT%H:%M:%S"))
        handler.addFilter(RedactingFilter())
        logger.addHandler(handler)
    logger.propagate = False

def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"tire_intel.{name}")
