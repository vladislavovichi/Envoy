from weakref import ref

from envoy.app.locks import SessionLocks


async def test_keyed_lock_stays_shared_until_all_users_release_it() -> None:
    locks = SessionLocks()
    first = locks.for_key("chat")
    async with first:
        second = locks.for_key("chat")
        assert first is second
        assert second.locked()
        observed = ref(second)
    del first
    assert observed() is second
    del second
    assert observed() is None
