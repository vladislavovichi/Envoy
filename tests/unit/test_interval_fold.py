from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from envoy.mandate.schema import DatetimeIssue

ZONE = ZoneInfo("Europe/Berlin")
EARLY = datetime(2026, 10, 25, 2, 45, tzinfo=ZONE)
LATE = datetime(2026, 10, 25, 2, 15, tzinfo=ZONE, fold=1)


def test_interval_order_across_autumn_clock_change() -> None:
    issue = DatetimeIssue(id="time", kind="datetime", choices=(EARLY,), ends=(LATE,))
    assert issue.ends == (LATE,)
    with pytest.raises(ValueError, match="must follow"):
        DatetimeIssue(id="time", kind="datetime", choices=(LATE,), ends=(EARLY,))
