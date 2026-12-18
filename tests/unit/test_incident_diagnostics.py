import asyncio
import json
from contextlib import suppress

from envoy.app.incident_diagnostics import Diagnosis, IncidentDiagnostics
from envoy.app.system_status import SystemStatus


async def test_incident_confirms_failure_and_sends_only_allowlisted_evidence() -> None:
    sampled = asyncio.Event()
    available = asyncio.Queue()
    requested = asyncio.Queue()
    container_unhealthy = False

    class Model:
        async def complete(self, request):
            requested.put_nowait(json.loads(request.data))
            return Diagnosis(
                summary="PostgreSQL не отвечает",
                likely_cause="Проверьте доступность базы",
                next_steps=["Посмотрите состояние pod"],
            )

    async def postgres():
        if not await available.get():
            raise ConnectionError("password=private-value")
        return True

    system = SystemStatus(telegram=None, postgres=postgres, redis=None, containers=None)
    diagnostics = IncidentDiagnostics(Model())

    async def sample():
        checks = await system.sample()
        checks["postgres", "container"] = not container_unhealthy
        sampled.set()
        return checks

    task = asyncio.create_task(diagnostics.monitor(sample, interval=0))

    async def next_sample(healthy):
        sampled.clear()
        available.put_nowait(healthy)
        await sampled.wait()

    try:
        async with asyncio.timeout(3):
            await next_sample(False)
            assert diagnostics.incident is None
            await next_sample(False)
            request = await requested.get()
            assert request == {
                "first_confirmed_at": diagnostics.incident["started_at"],
                "consecutive_failed_samples": 2,
                "checks": [{"service": "postgres", "check": "probe"}],
            }
            assert diagnostics.incident["active"]
            assert diagnostics.incident["state"] == "ready"

            container_unhealthy = True
            await next_sample(False)
            await next_sample(False)
            assert requested.empty()
            assert diagnostics.incident["state"] == "ready"
            assert len(diagnostics.incident["events"]) == 2

            container_unhealthy = False
            await next_sample(True)
            assert not diagnostics.incident["active"]
            assert diagnostics.incident["diagnosis"]["summary"] == "PostgreSQL не отвечает"
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
