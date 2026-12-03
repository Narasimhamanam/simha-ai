"""Shared worker loop for the existing FastAPI service or a dedicated Render process."""

import asyncio
import logging
import signal
from datetime import datetime, timezone

log = logging.getLogger("uvicorn.error")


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
    from services.outreach_worker import process_outreach_batches

    # Keep liveness independent of a long pass processing several owners.
    heartbeat = asyncio.create_task(_publish_heartbeat(stop_event)) if standalone else None
    try:
        while not stop_event.is_set():
            try:
                await process_outreach_batches()
            except Exception as exc:
                # No drafts, addresses, tokens or provider response bodies in logs.
                log.warning("Outreach worker pass failed (%s)", type(exc).__name__)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=4)
            except TimeoutError:
                continue
    finally:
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
