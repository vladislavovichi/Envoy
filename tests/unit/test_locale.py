from envoy.locale import tr
from envoy.telegram.profile import load_profile
from envoy.widgets.resources import load_widget


def test_unavailable_locale_uses_default_and_keeps_user_text_verbatim() -> None:
    assert (
        tr("meeting.title_with_place", locale="xx", place="Кафе {Север}")
        == "Встреча · Кафе {Север}"
    )
    assert load_widget("meeting", locale="xx") == load_widget("meeting", locale="ru")


def test_profile_can_override_only_the_menu_text(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "envoy.telegram.toml").write_text('menu_text = "Кабинет"\n', encoding="utf-8")
    profile = load_profile()
    assert profile is not None
    assert profile.menu_text == "Кабинет"
    assert profile.description == tr("profile.description")
