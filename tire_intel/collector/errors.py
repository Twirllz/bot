"""Translate Telethon/access errors into retryable or explicit failures."""

from __future__ import annotations

from tire_intel.utils.retry import RetryableError


def to_retryable(exc: Exception) -> Exception:
    """Convert known transient Telegram errors into :class:`RetryableError`.

    Telethon is optional; we detect its error types by name to avoid a hard
    import dependency in environments that only run tests/offline extraction.
    """
    name = type(exc).__name__
    if name in {"FloodWaitError", "SlowModeWaitError"}:
        seconds = float(getattr(exc, "seconds", 1) or 1)
        return RetryableError(f"Telegram rate limit: wait {seconds}s", retry_after=seconds)
    if name in {"ServerError", "RpcCallFailError", "TimedOutError"}:
        return RetryableError(f"Transient Telegram error: {name}: {exc}")
    if name in {
        "ChannelPrivateError",
        "ChannelInvalidError",
        "ChatAdminRequiredError",
        "UsernameInvalidError",
        "UsernameNotOccupiedError",
    }:
        return PermissionError(f"Channel not accessible: {exc}")
    return exc
