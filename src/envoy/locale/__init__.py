import json
from functools import cache
from importlib.resources import files
from typing import cast

FALLBACK_LOCALE = "ru"
DEFAULT_LOCALE = FALLBACK_LOCALE
SUPPORTED_LOCALES = frozenset({FALLBACK_LOCALE})


def resolve_locale(locale: str) -> str:
    tag = locale.strip().lower().replace("_", "-")
    while tag:
        if tag in SUPPORTED_LOCALES:
            return tag
        tag = tag.rpartition("-")[0]
    return FALLBACK_LOCALE


@cache
def _catalog(locale: str) -> dict[str, str]:
    resource = files().joinpath(f"{locale}.json")
    return cast(dict[str, str], json.loads(resource.read_text("utf-8")))


def message_template(key: str, *, locale: str = DEFAULT_LOCALE) -> str:
    template = _catalog(resolve_locale(locale)).get(key)
    return _catalog(FALLBACK_LOCALE)[key] if template is None else template


def tr(key: str, /, *, locale: str = DEFAULT_LOCALE, **values: object) -> str:
    return message_template(key, locale=locale).format_map(values)
