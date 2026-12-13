from html import escape

from envoy.domain.telegram import InlineButton, ReplyMarkup, TextEntity


def miniapp_markup(url: str) -> ReplyMarkup:
    return ReplyMarkup(((InlineButton("Открыть Mini App", style="primary", web_app_url=url),),))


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


def _escape_card_text(text: str, entities: tuple[TextEntity, ...]) -> str:
    encoded = text.encode("utf-16-le")
    parts = []
    end = 0
    for entity in entities:
        if entity.type != "code":
            continue
        start = entity.offset * 2
        parts.append(escape(encoded[end:start].decode("utf-16-le")))
        end = start + entity.length * 2
        code = escape(encoded[start:end].decode("utf-16-le"))
        parts.append(f"<code>{code}</code>")
    parts.append(escape(encoded[end:].decode("utf-16-le")))
    return "".join(parts)


def rich_card_html(text: str, markup: ReplyMarkup, entities: tuple[TextEntity, ...] = ()) -> str:
    formatted = _escape_card_text(text, entities)
    heading, gap, body = formatted.partition("\n\n")
    blocks = [f"<h3>{heading}</h3>"] if gap and heading and "\n" not in heading else []
    paragraphs = body if blocks else formatted
    for paragraph in paragraphs.split("\n\n"):
        if paragraph:
            lines = "<br>".join(paragraph.splitlines())
            blocks.append(f"<p>{lines}</p>")
    for row in markup.buttons:
        buttons = []
        for button in row:
            if not isinstance(button, InlineButton):
                button = InlineButton(*button)
            style = f' style="{button.style}"' if button.style else ""
            buttons.append(
                f'<tg-button type="callback_data" data="{escape(button.data)}"{style}>'
                f"{escape(button.text)}</tg-button>"
            )
        blocks.append(f"<tg-button-row>{''.join(buttons)}</tg-button-row>")
    return "".join(blocks)
