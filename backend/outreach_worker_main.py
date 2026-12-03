"""Shared worker loop for the existing FastAPI service or a dedicated Render process."""

import asyncio
import logging
import signal
from datetime import datetime, timezone
from time import monotonic

log = logging.getLogger("uvicorn.error")
POLL_INTERVAL_SECONDS = 4
INPROCESS_MAX_PASS_AGE_SECONDS = 90
# Local process state: neither another Render instance nor a previous deploy
# can supply readiness for a worker that has not polled in this process.
_inprocess_pass: tuple[asyncio.Event | None, float | None] = (None, None)


def inprocess_worker_ready() -> bool:
    stop_event, last_pass = _inprocess_pass
    if stop_event is None or stop_event.is_set() or last_pass is None:
        return False
    return 0 <= monotonic() - last_pass <= INPROCESS_MAX_PASS_AGE_SECONDS


async def _publish_heartbeat(stop_event: asyncio.Event):
    from database import _get_db

    while not stop_event.is_set():
        try:
            if (db := _get_db()) is not None:
                await db.agent_outreach_runtime.update_one(
                    {"_id": "standalone"}, {"$set": {"seenAt": datetime.now(timezone.utc)}}, upsert=True)
        except Exception as exc:
            log.warning("Outreach worker heartbeat failed (%s)", type(exc).__name__)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=30)
        except TimeoutError:
            continue


async def run_outreach_worker(stop_event: asyncio.Event, *, standalone: bool = False):
    from database import _get_db
    from services.outreach_worker import process_outreach_batches

    global _inprocess_pass

    if not standalone:
        _inprocess_pass = (stop_event, None)
    # Keep existing standalone liveness independent of a long pass processing several owners.
    heartbeat = asyncio.create_task(_publish_heartbeat(stop_event)) if standalone else None
    try:
        while not stop_event.is_set():
            healthy = False
            try:
                if standalone or _get_db() is not None:
                    await process_outreach_batches()
                    healthy = True
            except Exception as exc:
                # No drafts, addresses, tokens or provider response bodies in logs.
                log.warning("Outreach worker pass failed (%s)", type(exc).__name__)
            if not standalone and _inprocess_pass[0] is stop_event:
                _inprocess_pass = (stop_event, monotonic() if healthy else None)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=POLL_INTERVAL_SECONDS)
            except TimeoutError:
                continue
    finally:
        if not standalone and _inprocess_pass[0] is stop_event:
            _inprocess_pass = (None, None)
        if heartbeat:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)


async def main():
    from dotenv import load_dotenv
    load_dotenv()
    from database import ensure_indexes
    from routes.agent_batches import delivery_enabled, worker_mode

    if not delivery_enabled() or worker_mode() != "standalone":
        raise SystemExit("Standalone outreach worker is not enabled.")
    await ensure_indexes()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signum, stop.set)
    await run_outreach_worker(stop, standalone=True)


if __name__ == "__main__":
    asyncio.run(main())
