"""Background sweeper tasks (telegram-free).

Currently:
  * mission expiration (deadlines)   -> MISSION_SERVICE.expire_missions()
  * combat turn timeouts             -> COMBAT_SERVICE.expire_timed_out_turns()

Written with zero `telegram` imports so it can run in any process that shares
the database (tests, cron, worker).  ``bot.py`` drives it via ``run_sweepers``.
"""

import asyncio
import random

from services.logging_service import LOGGER

SWEEPER_INTERVAL_SECONDS = 30
SWEEPER_START_JITTER_SECONDS = (0, 5)


async def _run_sweepers_once() -> None:
    from services.mission_service import MISSION_SERVICE
    from services.combat_service import COMBAT_SERVICE

    try:
        expired = await asyncio.to_thread(MISSION_SERVICE.expire_missions)
        if expired:
            LOGGER.mission(f"Sweeper: expired {expired} mission(s)")
    except Exception as e:
        LOGGER.system(f"Sweeper error (missions): {e}", level="ERROR")

    try:
        forfeited = await asyncio.to_thread(COMBAT_SERVICE.expire_timed_out_turns)
        if forfeited:
            LOGGER.combat(f"Sweeper: forfeited {forfeited} timed-out turn(s)")
    except Exception as e:
        LOGGER.system(f"Sweeper error (combat turns): {e}", level="ERROR")

    try:
        from services.boss_service import BOSS_SERVICE

        respawned = await asyncio.to_thread(BOSS_SERVICE.respawn_due_sweep)
        if respawned:
            LOGGER.system(f"Sweeper: respawned {respawned} boss(es)")
    except Exception as e:
        LOGGER.system(f"Sweeper error (boss respawn): {e}", level="ERROR")


async def run_sweepers(
    stop_event: asyncio.Event,
    interval_seconds: int = SWEEPER_INTERVAL_SECONDS,
) -> None:
    """Run the sweepers every ``interval_seconds`` until ``stop_event`` is set."""
    low, high = SWEEPER_START_JITTER_SECONDS
    await asyncio.sleep(random.uniform(low, high))

    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)
            break
        except asyncio.TimeoutError:
            await _run_sweepers_once()