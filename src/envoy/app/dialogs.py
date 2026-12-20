import asyncio
from collections.abc import AsyncGenerator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol
from uuid import uuid4
from weakref import WeakValueDictionary

type ChatKey = tuple[str, int]

LEASE_SECONDS = 10
POLL_SECONDS = 0.1


class Transition(StrEnum):
    START = "start"
    STOP = "stop"
    RENEW_WORK = "renew_work"
    RENEW_STOP = "renew_stop"
    FINISH = "finish"
    FINISH_STOP = "finish_stop"


class DialogState(Protocol):
    async def transition(self, key: ChatKey, action: Transition, token: str) -> bool: ...


class MemoryDialogState:
    def __init__(self) -> None:
        self._running: dict[ChatKey, str] = {}
        self._stopping: dict[ChatKey, str] = {}

    async def transition(self, key: ChatKey, action: Transition, token: str) -> bool:
        worker, stopper = self._running.get(key), self._stopping.get(key)
        match action:
            case Transition.START if worker is None and stopper is None:
                self._running[key] = token
                return True
            case Transition.STOP if stopper in (None, token):
                self._stopping[key] = token
                return worker is None
            case Transition.RENEW_WORK if worker == token:
                if stopper is not None:
                    raise DialogStopped
                return True
            case Transition.RENEW_STOP:
                return stopper == token
            case Transition.FINISH if worker == token:
                del self._running[key]
                return True
            case Transition.FINISH_STOP if stopper == token:
                del self._stopping[key]
                return True
        return False


@dataclass
class DialogAdmission:
    stopped: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def valid(self) -> bool:
        return not self.stopped.is_set()


class DialogStopped(Exception):
    pass


class DialogMachine:
    def __init__(self, state: DialogState) -> None:
        self._state = state
        self._admissions: WeakValueDictionary[ChatKey, DialogAdmission] = WeakValueDictionary()

    def admission(self, key: ChatKey) -> DialogAdmission:
        admission = self._admissions.get(key)
        if admission is None:
            admission = DialogAdmission()
            self._admissions[key] = admission
        return admission

    def work(
        self, key: ChatKey, admission: DialogAdmission | None = None
    ) -> AbstractAsyncContextManager[None]:
        return self._run(key, stop=False, admission=admission or self.admission(key))

    def cancel_admissions(self, key: ChatKey) -> None:
        if (previous := self._admissions.pop(key, None)) is not None:
            previous.stopped.set()

    def stop(self, key: ChatKey) -> AbstractAsyncContextManager[None]:
        return self._run(key, stop=True, admission=None)

    @asynccontextmanager
    async def _run(
        self, key: ChatKey, *, stop: bool, admission: DialogAdmission | None
    ) -> AsyncGenerator[None]:
        state = self._state
        token = uuid4().hex
        start, renew, finish = (
            (Transition.STOP, Transition.RENEW_STOP, Transition.FINISH_STOP)
            if stop
            else (Transition.START, Transition.RENEW_WORK, Transition.FINISH)
        )
        if stop:
            self.cancel_admissions(key)
        failure: Exception | None = None

        async def watch(deadline: asyncio.Timeout) -> None:
            nonlocal failure
            try:
                while True:
                    if admission is None:
                        await asyncio.sleep(POLL_SECONDS)
                    else:
                        try:
                            async with asyncio.timeout(POLL_SECONDS):
                                await admission.stopped.wait()
                        except TimeoutError:
                            pass
                        else:
                            raise DialogStopped
                    if not await state.transition(key, renew, token):
                        raise RuntimeError("Dialog lease expired")
            except Exception as exc:
                failure = exc
            deadline.reschedule(asyncio.get_running_loop().time())

        try:
            while admission is None or admission.valid:
                if await state.transition(key, start, token):
                    break
                await asyncio.sleep(POLL_SECONDS)
            if admission is not None and not admission.valid:
                raise DialogStopped
            try:
                async with asyncio.timeout(None) as deadline:
                    watcher = asyncio.create_task(watch(deadline))
                    try:
                        yield
                    finally:
                        watcher.cancel()
                        await asyncio.gather(watcher, return_exceptions=True)
            except TimeoutError:
                if not deadline.expired():
                    raise
                assert failure is not None
                raise failure from None
        finally:
            await state.transition(key, finish, token)
