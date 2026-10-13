import structlog

from envoy.app.jobs import ScheduledJobs
from envoy.app.ports import SessionRepository
from envoy.app.processor import UpdateProcessor

logger = structlog.get_logger()


class Recovery:
    def __init__(
        self,
        sessions: SessionRepository,
        processor: UpdateProcessor,
        jobs: ScheduledJobs,
    ) -> None:
        self._sessions = sessions
        self._processor = processor
        self._jobs = jobs

    async def resume(self) -> None:
        for record in await self._sessions.list_active():
            try:
                await self._processor.resume(record)
            except Exception:
                logger.exception("session_resume_failed", sid=str(record.id))
        await self._jobs.run_due()
