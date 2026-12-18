<div align="center">

# Envoy

**Агент для переговоров в Telegram**

Задайте удобное время, места и пределы полномочий. Envoy согласует встречу в Telegram Business и обратится к вам, когда потребуется решение.

[![CI](https://github.com/vladislavovichi/Envoy/actions/workflows/ci.yml/badge.svg)](https://github.com/vladislavovichi/Envoy/actions/workflows/ci.yml)
[![Python 3.15](https://img.shields.io/badge/Python-3.15-3776AB?logo=python&logoColor=white)](pyproject.toml)

[Быстрый старт](#быстрый-старт) · [Документация](#документация) · [Релизы](https://github.com/vladislavovichi/Envoy/releases)

</div>

## Как это работает

Владелец задаёт **мандат** с предпочтениями и жёсткими ограничениями. Языковая модель извлекает условия из переписки и формулирует ответы. Переговорный движок выбирает ход, а `Authorizer` проверяет его по мандату.

- **Встречи в Telegram Business.** Отправьте `/envoy` в чате с собеседником. Envoy спросит, когда и где ему удобно встретиться, предложит подходящий вариант и пришлёт подтверждение и напоминание.
- **Личный кабинет.** В Mini App можно опубликовать условия, посмотреть расписание и подключить Яндекс Календарь.
- **Переговоры между агентами.** Оба участника подключают один и тот же бот Envoy к своим аккаунтам Telegram Business. Envoy подбирает встречу по опубликованным условиям обоих участников. Сценарий, в котором у каждого участника свой бот, отложен. [Сценарии Telegram](docs/telegram.md#два-аккаунта-подключены-к-одному-envoy)

## Быстрый старт

Envoy по умолчанию использует Docker Compose. Для CLI понадобятся Bash, `uv`, `curl`, `jq` и Docker с Compose v2. Для запуска бота подготовьте его токен, ваш числовой Telegram ID и API-ключ Caila.

```bash
curl -fsSL https://raw.githubusercontent.com/vladislavovichi/Envoy/main/scripts/install.sh | bash
cd ~/envoy
envoy init db
envoy init redis
envoy init bot
envoy up all
envoy status all
```

Если `envoy` отсутствует в `PATH`, используйте полный путь из вывода установщика. Отправьте боту `/start` в личном чате. Чтобы открыть Mini App из Telegram, [опубликуйте его по HTTPS](docs/installation.md#публикация-mini-app-по-https). Далее [подключите Telegram Business и задайте условия встречи](docs/telegram.md#первая-встреча).

## Документация

| Раздел | Содержание |
| --- | --- |
| [Установка и обновление](docs/installation.md) | CLI, конфигурация, HTTPS и миграции |
| [Kubernetes](docs/kubernetes.md) | Дополнительный вариант установки, перенос данных и эксплуатация |
| [Сценарии Telegram](docs/telegram.md) | Встречи, календарь, доступ, ключи и согласование через общий бот |
| [Эксплуатация](docs/operations.md) | Диагностика, восстановление подключения, логи и метрики |
| [Архитектура](docs/architecture.md) | Поток обработки, границы ответственности, протокол и хранилища |
| [Разработка](docs/development.md) | Локальная среда, тесты, сборка и выпуск релизов |
| [Статус реализации](docs/status.md) | Готовность сценариев, проектная спецификация и отчёты |

## Авторские права

All rights reserved.
