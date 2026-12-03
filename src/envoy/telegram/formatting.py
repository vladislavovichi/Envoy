from envoy.domain.telegram import TextEntity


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
