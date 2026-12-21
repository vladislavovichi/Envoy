from collections.abc import Awaitable, Callable
from datetime import timedelta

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
            if job not in await self._scheduler.pending(job.session):
                continue
            try:
                with observe("job", job.kind):
                    await self._execute(job)
            except Exception as error:
                attempts = job.attempts + 1
                retry_at = (
                    self._clock.now() + timedelta(seconds=5 * 2**job.attempts)
                    if attempts < 5
                    else None
                )
                failure = type(error).__name__[:100]
                await self._scheduler.fail(job, failure, retry_at)
                logger.exception(
                    "job_failed",
                    key=job.key,
                    session_id=str(job.session),
                    kind=job.kind,
                    attempts=attempts,
                    error=failure,
                    terminal=retry_at is None,
                )
