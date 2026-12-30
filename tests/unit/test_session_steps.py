from dataclasses import replace
from uuid import UUID

from envoy.app.steps import COMPILED_CACHE_SIZE
from envoy.domain.ids import MandateId, owner_for_user
from tests.support.harness import OWNER_USER, build_harness
from tests.support.mandates import meeting_mandate


async def test_compile_evicts_least_recently_used_mandate() -> None:
    steps = build_harness().pipeline.steps
    draft = await steps.mandates.save_draft(
        owner_for_user(OWNER_USER), meeting_mandate(), b"s" * 32
    )
    stored = [replace(draft, id=MandateId(UUID(int=i))) for i in range(COMPILED_CACHE_SIZE + 1)]
    compiled = [steps.compile(item) for item in stored[:-1]]

    assert steps.compile(stored[0]) is compiled[0]
    steps.compile(stored[-1])
    assert steps.compile(stored[0]) is compiled[0]
    assert steps.compile(stored[1]) is not compiled[1]
