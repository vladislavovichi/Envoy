import re
from html import escape
from itertools import pairwise

from envoy.domain.telegram import InlineButton, ReplyMarkup, TextEntity
from envoy.locale import tr

_INLINE_TAGS = {
    "bold": "b",
    "italic": "i",
    "underline": "u",
    "strikethrough": "s",
    "code": "code",
    "spoiler": "tg-spoiler",
}
_FIELD = re.compile(r"([\w @/()]{1,28} — )(\S.*)")


def miniapp_markup(url: str, *, rich: bool = False) -> ReplyMarkup:
    return ReplyMarkup(
        ((InlineButton(tr("profile.open_miniapp"), style="primary", web_app_url=url),),),
        rich=rich,
        allow_fallback=not rich,
    )


def _utf16_length(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def heading_entities(text: str, commands: tuple[str, ...] = ()) -> tuple[TextEntity, ...]:
    heading = text.partition("\n")[0]
    entities = [TextEntity("bold", 0, _utf16_length(heading))] if heading else []
    for command in commands:
        index = text.find(command, len(heading))
        if index != -1:
            entities.append(TextEntity("code", _utf16_length(text[:index]), _utf16_length(command)))
    return tuple(sorted(entities, key=lambda entity: entity.offset))


def _rich_line(line: str, offset: int, entities: tuple[TextEntity, ...]) -> str:
    positions = [offset]
    for character in line:
        positions.append(positions[-1] + (2 if ord(character) > 0xFFFF else 1))
    spans = [
        (entity.offset, entity.offset + entity.length, _INLINE_TAGS[entity.type])
        for entity in entities
        if entity.type in _INLINE_TAGS and entity.length > 0
    ]
    field = _FIELD.fullmatch(line)
    if field and not any(start < positions[-1] and end > offset for start, end, _ in spans):
        return f"<b>{escape(field[1])}</b>{escape(field[2])}"
    borders = {offset, positions[-1]}
    for start, end, _ in spans:
        if start in positions:
            borders.add(start)
        if end in positions:
            borders.add(end)
    indexes = {position: index for index, position in enumerate(positions)}
    boundaries = sorted(borders)
    parts = []
    for start, end in pairwise(boundaries):
        part = escape(line[indexes[start] : indexes[end]])
        for _, _, tag in reversed([span for span in spans if span[0] <= start and end <= span[1]]):
            part = f"<{tag}>{part}</{tag}>"
        parts.append(part)
    return "".join(parts)


def _rich_button(raw: InlineButton | tuple[str, str]) -> str:
    button = raw if isinstance(raw, InlineButton) else InlineButton(*raw)
    if button.web_app_url is not None:
        kind, attribute, value = "web_app", "url", button.web_app_url
    elif button.url is not None:
        kind, attribute, value = "url", "url", button.url
    else:
        kind, attribute, value = "callback_data", "data", button.data
    style = f' style="{button.style}"' if button.style else ""
    return (
        f'<tg-button type="{kind}" {attribute}="{escape(value)}"{style}>'
        f"{escape(button.text)}</tg-button>"
    )


def rich_card_html(
    text: str, markup: ReplyMarkup | None = None, entities: tuple[TextEntity, ...] = ()
) -> str:
    blocks = []
    offset = 0
    paragraphs = text.split("\n\n")
    for index, paragraph in enumerate(paragraphs):
        lines = []
        heading = (
            index == 0
            and bool(paragraph.strip())
            and "\n" not in paragraph
            and len(paragraph) <= 100
            and len(paragraphs) > 1
            and not _FIELD.fullmatch(paragraph)
        )
        for line in paragraph.split("\n"):
            inline = tuple(
                entity
                for entity in entities
                if not (
                    heading
                    and entity.type == "bold"
                    and entity.offset == 0
                    and entity.length == _utf16_length(line)
                )
            )
            lines.append(_rich_line(line, offset, inline))
            offset += _utf16_length(line) + 1
        offset += 1
        if paragraph:
            tag = "h3" if heading else "p"
            blocks.append(f"<{tag}>{'<br>'.join(lines)}</{tag}>")
    if markup is not None:
        for row in markup.buttons:
            blocks.append(f"<tg-button-row>{''.join(map(_rich_button, row))}</tg-button-row>")
    return "".join(blocks)
