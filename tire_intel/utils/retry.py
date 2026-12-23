"""Async retry with exponential backoff and explicit rate-limit support."""
from __future__ import annotations
import asyncio, logging, random
from collections.abc import Awaitable, Callable
from typing import TypeVar

logger = logging.getLogger(__name__)
T = TypeVar("T")

class RetryableError(Exception):
    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after

async def retry_async(operation: Callable[[], Awaitable[T]], *, attempts: int = 3, base_delay: float = 0.5, max_delay: float = 30.0, label: str = "operation") -> T:
    last_error: Exception | None = None
    for attempt in range(1, max(1, attempts) + 1):
        try:
            return await operation()
        except RetryableError as exc:
            last_error = exc
            delay = exc.retry_after if exc.retry_after is not None else min(max_delay, base_delay * (2 ** (attempt - 1)))
        except (OSError, TimeoutError) as exc:
            last_error = exc
            delay = min(max_delay, base_delay * (2 ** (attempt - 1)))
        delay += random.uniform(0, 0.1 * delay)
        if attempt < attempts:
            logger.warning("%s failed (attempt %d/%d): %s; retrying in %.1fs", label, attempt, attempts, last_error, delay)
            await asyncio.sleep(delay)
    assert last_error is not None
    raise last_error
