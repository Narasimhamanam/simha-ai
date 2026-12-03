"""In-process readiness reflects a real pass, not an environment flag."""
import asyncio

import pytest
from pymongo.errors import ServerSelectionTimeoutError

import outreach_worker_main as worker
from routes.agent_batches import delivery_readiness


def test_readiness_tracks_real_completed_poll_and_expires(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(worker, "monotonic", lambda: clock[0])
    monkeypatch.setattr("database._get_db", lambda: object())

    async def exercise():
        entered = asyncio.Event()
        complete = asyncio.Event()
        stop = asyncio.Event()

        async def check():
            entered.set()
            await complete.wait()

        monkeypatch.setattr("services.outreach_worker.process_outreach_batches", check)
        assert worker.inprocess_worker_ready() is False
        task = asyncio.create_task(worker.run_outreach_worker(stop))
        try:
            await asyncio.wait_for(entered.wait(), 1)
            assert not worker.inprocess_worker_ready()
            complete.set()
            await asyncio.sleep(0)
            assert worker.inprocess_worker_ready()
            clock[0] += worker.INPROCESS_MAX_PASS_AGE_SECONDS + 1
            assert not worker.inprocess_worker_ready()
            clock[0] = 100.0
            assert worker.inprocess_worker_ready()
            stop.set()
            assert not worker.inprocess_worker_ready()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        assert not worker.inprocess_worker_ready()

    asyncio.run(exercise())


@pytest.mark.parametrize("restore_db", [False, True])
def test_missing_database_cannot_create_readiness_and_poll_recovers(monkeypatch, restore_db):
    available = [None]
    monkeypatch.setattr("database._get_db", lambda: available[0])
    monkeypatch.setattr(worker, "POLL_INTERVAL_SECONDS", 0.001)

    async def exercise():
        entered = asyncio.Event()
        stop = asyncio.Event()

        async def check():
            entered.set()

        monkeypatch.setattr("services.outreach_worker.process_outreach_batches", check)
        task = asyncio.create_task(worker.run_outreach_worker(stop))
        try:
            await asyncio.sleep(0)
            assert not worker.inprocess_worker_ready()
            assert not entered.is_set()
            if restore_db:
                available[0] = object()
                await asyncio.wait_for(entered.wait(), 1)
                assert worker.inprocess_worker_ready()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        assert not worker.inprocess_worker_ready()

    asyncio.run(exercise())


def test_failed_pass_clears_ready_and_next_pass_restores_it(monkeypatch):
    monkeypatch.setattr("database._get_db", lambda: object())
    monkeypatch.setattr(worker, "POLL_INTERVAL_SECONDS", 0.001)

    async def exercise():
        ready, failed, recovered = (asyncio.Event() for _ in range(3))
        release_failure, release_recovery, stop = (asyncio.Event() for _ in range(3))
        passes = 0

        async def check():
            nonlocal passes
            passes += 1
            if passes == 1:
                ready.set()
            elif passes == 2:
                await release_failure.wait()
                failed.set()
                raise ServerSelectionTimeoutError("synthetic")
            elif passes == 3:
                await release_recovery.wait()
                recovered.set()

        monkeypatch.setattr("services.outreach_worker.process_outreach_batches", check)
        task = asyncio.create_task(worker.run_outreach_worker(stop))
        try:
            await asyncio.wait_for(ready.wait(), 1)
            assert worker.inprocess_worker_ready()
            release_failure.set()
            await asyncio.wait_for(failed.wait(), 1)
            assert not worker.inprocess_worker_ready()
            release_recovery.set()
            await asyncio.wait_for(recovered.wait(), 1)
            assert worker.inprocess_worker_ready()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        assert not worker.inprocess_worker_ready()

    asyncio.run(exercise())


def test_standalone_failed_heartbeat_lookup_is_unavailable(monkeypatch):
    monkeypatch.setenv("AGENT_OUTREACH_WORKER_ENABLED", "true")
    monkeypatch.setenv("AGENT_OUTREACH_WORKER_MODE", "standalone")

    class Unreachable:
        agent_outreach_runtime = None

        def __init__(self):
            self.agent_outreach_runtime = self

        async def find_one(self, *args, **kwargs):
            raise ServerSelectionTimeoutError("synthetic")

    status = asyncio.run(delivery_readiness(Unreachable()))
    assert status["deliveryAvailable"] is False
    assert "not reachable" in status["deliveryReason"]
