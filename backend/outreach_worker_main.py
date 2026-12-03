"""Shared worker loop for the existing FastAPI service or a dedicated Render process."""

import asyncio
import logging
import os
import signal

log = logging.getLogger("uvicorn.error")


async def run_outreach_worker(stop_event: asyncio.Event):
    from services.outreach_worker import process_outreach_batches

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


async def main():
    from dotenv import load_dotenv
    load_dotenv()
    from database import ensure_indexes
    from routes.agent_batches import delivery_enabled

    if not delivery_enabled() or os.getenv("AGENT_OUTREACH_WORKER_MODE") != "standalone":
        raise SystemExit("Standalone outreach worker is not enabled.")
    await ensure_indexes()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signum, stop.set)
    await run_outreach_worker(stop)


if __name__ == "__main__":
    asyncio.run(main())
