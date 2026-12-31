from uuid import UUID

from envoy.app.renderer import TemplateRenderer
from envoy.domain.ids import MandateId
from envoy.domain.offer import Offer
from envoy.security.projection import OfferProjection, OwnerCard, OwnerCardProjection
from tests.support.mandates import RESERVATION, SLOTS, WEIGHT_TIME, meeting_mandate

RENDERER = TemplateRenderer("Europe/Moscow")
OFFER = Offer(values={"time": SLOTS[0], "place": "cafe"})


def test_offer_text_contains_only_offer_values() -> None:
    text = RENDERER.offer(OFFER)
    assert "01.12.2026 12:00" in text
    assert "cafe" in text
    for private in (str(RESERVATION), str(WEIGHT_TIME), "office", "station"):
        assert private not in text
    assert RENDERER.accept(OFFER).startswith("Договорились")
    assert "cafe" in RENDERER.deal_summary(OFFER)


def test_disclosure_names_agent_and_owner() -> None:
    text = RENDERER.disclosure("Анна", "Envoy")
    assert "Envoy" in text
    assert "Анна" in text
    assert "ИИ-агент" in text


def test_clarification_and_rejection_have_no_reasons() -> None:
    assert RENDERER.clarification(["time", "place"]) == "Когда и где вам удобно встретиться?"
    assert "round_limit" not in RENDERER.rejection("round_limit")


def test_owner_notice_with_and_without_link() -> None:
    assert "разрешение отвечать" in RENDERER.owner_notice("reply_window_closed")
    linked = RENDERER.owner_notice("translator_failed", "https://t.me/envoy_bot/5")
    assert linked.endswith("https://t.me/envoy_bot/5")
    assert RENDERER.owner_notice("custom") == "Envoy: custom."


def test_escalation_card_has_buttons_and_projected_terms() -> None:
    projection = OwnerCardProjection().project(OwnerCard(OFFER, "confirm_action"))
    card = RENDERER.escalation(projection, 42)
    assert "cafe" in card.text
    assert "01.12.2026 12:00" in card.text
    assert [(button.data, button.style) for button in card.buttons[0]] == [
        ("approve:42", "success"),
        ("decline:42", "danger"),
    ]
    empty = RENDERER.escalation({"offer": None, "reason": "x"}, 1)
    assert "—" in empty.text
    assert dict(OfferProjection().project(OFFER)) == {"place": "cafe", "time": SLOTS[0].isoformat()}


def test_mandate_draft_card_lists_values() -> None:
    card = RENDERER.mandate_draft(meeting_mandate(), MandateId(UUID(int=5)))
    assert "station" in card.text
    assert card.markup() is not None
    assert card.buttons[0][0].data.startswith("mandate_confirm:")


def test_time_zone_follows_the_offer_and_reminder() -> None:
    for text in (RENDERER.offer(OFFER), RENDERER.reminder(OFFER)):
        assert "Часовой пояс — Europe/Moscow" in text
    assert "Часовой пояс" not in RENDERER.offer(Offer(values={"place": "cafe"}))


def test_clarifications_and_closure_explain_the_next_step() -> None:
    assert "до 15:30" in RENDERER.clarification(["end"])
    assert "длительность" in RENDERER.clarification(["place", "duration"])
    assert "другими условиями" in RENDERER.rejection("no_new_offer")
    assert "отменяю подбор" in RENDERER.rejection("counterpart_rejected")


def test_date_like_venue_survives_offer_and_confirmation() -> None:
    offer = Offer(values={"time": SLOTS[0], "place": "20261201"})
    for text in (RENDERER.offer(offer), RENDERER.accept(offer), RENDERER.deal_summary(offer)):
        assert "20261201" in text
        assert "01.12.2026 12:00" in text
