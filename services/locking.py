"""In-process per-resource lock manager.

SQLite serializes *writers* only inside ``BEGIN IMMEDIATE`` transactions
(``database.Database.transaction``), and ``DB.execute`` commits each statement
on its own connection.  Multi-step service operations such as

    check stock -> check balance -> debit -> grant item -> decrement stock

are therefore read-check-then-write races when two requests hit the same
resource at once.  Every service mutation that spans several ``DB.execute`` /
``DB.fetch*`` calls must hold a per-resource lock while it runs.

Design rules:

* Keys are tuples ``(domain, resource_id)``, e.g. ``("combat", session_id)``.
* Locks are re-entrant ('threading.RLock'), so a locked method may safely call
  another locked method on the same resource from the same thread.
* ``locked(*keys)`` acquires keys in sorted order to guarantee a consistent
  global ordering for a single call site.
* Never acquire an in-process lock inside a ``DB.transaction()`` that already
  holds ``BEGIN IMMEDIATE`` while waiting on another in-process lock: keep the
  DB write lock as the innermost lock so lock ordering is always
  "in-process lock -> DB write lock".

The bot is a single process, so these locks fully cover the production
concurrency surface.  Cross-process safety would additionally rely on SQLite's
write serialization inside ``BEGIN IMMEDIATE`` transactions.
"""

import threading
from collections import defaultdict
from contextlib import contextmanager
from typing import Any, List, Tuple

LockKey = Tuple[str, Any]


class ResourceLock:
    def __init__(self):
        self._locks: "defaultdict[LockKey, threading.RLock]" = defaultdict(threading.RLock)
        self._guard = threading.Lock()

    def _get(self, key: LockKey) -> threading.RLock:
        lock = self._locks.get(key)
        if lock is None:
            with self._guard:
                lock = self._locks.get(key)
                if lock is None:
                    lock = threading.RLock()
                    self._locks[key] = lock
        return lock

    @contextmanager
    def locked(self, *keys: LockKey):
        """Acquire the locks for ``keys`` (sorted to avoid deadlock) for the
        duration of the block.  Keys are tuples; sorting is by their elements.

        Usage::

            with RESOURCE_LOCK.locked(("combat", session_id)):
                ...
            with RESOURCE_LOCK.locked(("inv", cid), ("shop_item", shop_item_id)):
                ...
        """
        ordered: List[LockKey] = sorted(keys)
        acquired: List[threading.RLock] = [self._get(k) for k in ordered]
        for lock in acquired:
            lock.acquire()
        try:
            yield
        finally:
            for lock in reversed(acquired):
                lock.release()


RESOURCE_LOCK = ResourceLock()