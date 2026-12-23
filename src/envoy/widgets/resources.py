import json
import re
from functools import cache
from html import escape
from importlib.resources import files
from typing import Literal

from envoy.locale import DEFAULT_LOCALE, message_template, resolve_locale

type WidgetKind = Literal["dashboard", "escalation", "summary", "mandate", "meeting"]

CURRENT_VERSION = 1
WIDGET_KINDS: tuple[WidgetKind, ...] = ("dashboard", "escalation", "summary", "mandate", "meeting")
_MESSAGE = re.compile(r"\{\{(html|js):([a-z0-9_.]+)\}\}")


def widget_version(kind: WidgetKind) -> int:
    return 2 if kind in {"dashboard", "escalation"} else CURRENT_VERSION


def load_widget(
    kind: WidgetKind, version: int | None = None, *, locale: str = DEFAULT_LOCALE
) -> str:
    return _load_widget(
        kind, widget_version(kind) if version is None else version, resolve_locale(locale)
    )


@cache
def _load_widget(kind: WidgetKind, version: int, locale: str) -> str:
    resource = files("envoy.widgets").joinpath("resources", f"{kind}-v{version}.html")

    def render(match: re.Match[str]) -> str:
        value = message_template(match[2], locale=locale)
        if match[1] == "html":
            return escape(value)
        return json.dumps(value, ensure_ascii=False).replace("<", "\\u003c")

    html = resource.read_text("utf-8").replace("{{lang}}", locale)
    return _MESSAGE.sub(render, html)
