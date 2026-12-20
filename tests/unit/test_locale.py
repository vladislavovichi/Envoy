import json
import re
from pathlib import Path
from string import Formatter

import pytest

from envoy import locale
from envoy.locale import tr
from envoy.telegram.profile import load_profile
from envoy.widgets.resources import load_widget


def test_unavailable_locale_uses_default_and_keeps_user_text_verbatim() -> None:
    assert (
        tr("meeting.title_with_place", locale="xx", place="Кафе {Север}")
        == "Встреча · Кафе {Север}"
    )
    assert load_widget("meeting", locale="xx") == load_widget("meeting", locale="ru")


def test_locale_resolution_prefers_specific_catalog_and_falls_back_to_parent(monkeypatch) -> None:
    monkeypatch.setattr(locale, "SUPPORTED_LOCALES", {"ru", "en", "en-gb"})
    assert locale.resolve_locale("EN_gb") == "en-gb"
    assert locale.resolve_locale("en-US") == "en"
    assert locale.resolve_locale("de-DE") == "ru"


def _unique_messages(pairs: list[tuple[str, str]]) -> dict[str, str]:
    messages = {}
    for key, template in pairs:
        if key in messages:
            raise ValueError(f"Duplicate translation key: {key}")
        messages[key] = template
    return messages


def _python_parameters(template: str) -> set[str]:
    parameters = set()
    for _, name, spec, _ in Formatter().parse(template):
        if name is not None:
            assert name.isidentifier(), f"Expected a named parameter, got {name!r}"
            parameters.add(name)
            parameters.update(_python_parameters(spec))
    return parameters


def _miniapp_parameters(template: str) -> set[str]:
    placeholder = re.compile(r"\{(\w+)\}", re.ASCII)
    assert not re.search(r"[{}]", placeholder.sub("", template)), "Invalid placeholder"
    return set(placeholder.findall(template))


@pytest.mark.parametrize(
    ("directory", "parameters"),
    [
        ("src/envoy/locale", _python_parameters),
        ("miniapp/src/locales", _miniapp_parameters),
    ],
)
def test_catalogs_preserve_translation_keys_and_parameters(directory, parameters) -> None:
    catalog_dir = Path(__file__).resolve().parents[2] / directory
    contracts: dict[str, set[str]] = {}
    default = catalog_dir / f"{locale.FALLBACK_LOCALE}.json"
    for path in [default, *sorted(set(catalog_dir.glob("*.json")) - {default})]:
        try:
            messages = json.loads(path.read_text("utf-8"), object_pairs_hook=_unique_messages)
        except ValueError as error:
            pytest.fail(f"{path}: {error}")
        assert isinstance(messages, dict), path
        for key, template in messages.items():
            assert isinstance(template, str), f"{path}:{key} must be a string"
            try:
                names = parameters(template)
            except (AssertionError, ValueError) as error:
                pytest.fail(f"{path}:{key}: {error}")
            if path == default:
                contracts[key] = names
            else:
                assert key in contracts, f"{path}: unexpected key {key}"
                assert (
                    names == contracts[key]
                ), f"{path}:{key}: expected parameters {contracts[key]}"


def test_profile_can_override_only_the_menu_text(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "envoy.telegram.toml").write_text('menu_text = "Кабинет"\n', encoding="utf-8")
    profile = load_profile()
    assert profile is not None
    assert profile.menu_text == "Кабинет"
    assert profile.description == tr("profile.description")
