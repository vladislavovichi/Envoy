<div align="center">

# Envoy

**Агент для переговоров в Telegram**

Задайте условия встречи или сделки. Envoy согласует детали в пределах ваших полномочий и запросит решение, если нужно выйти за их границы.

[![CI](https://github.com/vladislavovichi/Envoy/actions/workflows/ci.yml/badge.svg)](https://github.com/vladislavovichi/Envoy/actions/workflows/ci.yml)
[![Python 3.15](https://img.shields.io/badge/Python-3.15-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Лицензия Apache 2.0](https://img.shields.io/badge/License-Apache%202.0-blue)](LICENSE)

[Установка](#установка) · [Быстрый старт](#быстрый-старт) · [Документация](#документация) · [Релизы](https://github.com/vladislavovichi/Envoy/releases)

</div>

## Зачем Envoy

Владелец задаёт **мандат** с предпочтениями и жёсткими ограничениями. Языковая модель разбирает сообщения и формулирует ответы. Детерминированный движок выбирает ход, а `Authorizer` проверяет его по мандату.

- **Встречи в Telegram Business.** Агент предлагает время и место, запрашивает подтверждение владельца и открывает чек-лист после согласования.
- **Переговоры между агентами.** Агенты обмениваются подписанными предложениями. Владелец может настроить и подписать мандат в Mini App.
- **Приватное сравнение.** Агенты находят общий слот без раскрытия остальных и проверяют, пересекаются ли допустимые диапазоны цен.
- **Журнал и исполнение.** Подписанный журнал фиксирует ход переговоров. Для сделок между агентами доступны залог в Telegram Stars и разбор споров.

Реализованы фазы 0–3. Состояние ручных проверок в Telegram и ограничения перечислены в [статусе реализации](docs/status.md).

## Установка

Установите CLI из GitHub Releases. Нужны `uv`, `curl` и `jq`. Команда доступна после публикации первого стабильного релиза.

```bash
wheel_url=$(curl -fsSL https://api.github.com/repos/vladislavovichi/Envoy/releases/latest |
  jq -er '.assets[] | select(.name | test("^envoy-.*[.]whl$")) | .browser_download_url') &&
  uv tool install --upgrade --python 3.15 "$wheel_url"
```

## Быстрый старт

Подготовьте `.env` по [примеру конфигурации](.env.example). При использовании PostgreSQL сначала выполните `envoy migrate`.

```bash
envoy run
```

## Документация

| Раздел | Содержание |
| --- | --- |
| [Установка и обновление](docs/installation.md) | CLI, Docker-образ, переменные окружения и миграции |
| [Сценарии Telegram](docs/telegram.md) | Business-чаты, Mini App, переговоры агентов, приватность и залог |
| [Архитектура](docs/architecture.md) | Мандат, движок, протокол, журнал и структура репозитория |
| [Разработка](docs/development.md) | Локальный запуск, тесты, покрытие и выпуск релиза |
| [Статус реализации](docs/status.md) | Фазы, отчёты и ручные проверки |
| [Спецификация](docs/superpowers/specs/2026-11-10-envoy-design.md) | Проектные решения и запланированные возможности |

## Лицензия

[Apache License 2.0](LICENSE)
