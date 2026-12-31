from envoy.app.meeting_details import suggested_meeting_title
from envoy.domain.offer import Offer
from envoy.locale import tr


def test_conference_link_is_not_copied_into_calendar_title() -> None:
    for place in ("meet.google.com/abc-def", "  WWW.EXAMPLE.COM/secret", "Zoom zoom.us/j/123"):
        assert suggested_meeting_title(Offer(values={"place": place})) == tr("meeting.online_title")
    assert "Кафе" in suggested_meeting_title(Offer(values={"place": "Кафе"}))
