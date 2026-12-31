import pytest

from envoy.domain.telegram import UnsupportedUpdate
from envoy.telegram.mapping import map_update


@pytest.mark.parametrize("identity", [None, "invalid", float("inf")])
def test_bad_update_id_does_not_break_fallback(identity: object) -> None:
    assert map_update({"update_id": identity}) == UnsupportedUpdate(0)
    assert map_update({"update_id": 42, "message": {}}) == UnsupportedUpdate(42)
