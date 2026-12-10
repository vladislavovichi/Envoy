from collections.abc import Awaitable, Callable

import structlog

from envoy.app.ports import Job, Scheduler
from envoy.observability.metrics import observe
from envoy.ports.clock import Clock

logger = structlog.get_logger()


class ScheduledJobs:
    def __init__(
        self, scheduler: Scheduler, execute: Callable[[Job], Awaitable[None]], clock: Clock
    ) -> None:
        self._scheduler = scheduler
        self._execute = execute
        self._clock = clock

    async def run_due(self) -> None:
        for job in await self._scheduler.due(self._clock.now()):
            try:
                with observe("job", job.kind):
                    await self._execute(job)
            except Exception:
                logger.exception("job_failed", key=job.key)
