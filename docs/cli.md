# Команды CLI

Выполняйте команды из каталога, где находятся `envoy.toml` и `.env`. CLI использует этот каталог для конфигурации, журналов и состояния локальных процессов. [Установка](installation.md) · [Конфигурация](configuration.md)

```bash
envoy --version
envoy --help
envoy up --help
```

## Инициализация

| Команда | Действие |
| --- | --- |
| `envoy init db` | Подготавливает PostgreSQL и применяет миграции. При заданном `ENVOY_DATABASE_URL` использует внешнюю БД. |
| `envoy init redis` | Запускает локальный Redis и записывает URL подключения в `.env`. |
| `envoy init bot` | Дополняет конфигурацию, запрашивает недостающие реквизиты и создаёт ключи. |

У `init bot` есть параметры `--owner-id` и `--miniapp-url` для первичной настройки и `--no-input` для подготовки файлов без запросов. Замена некорректных ключей описана в [конфигурации](configuration.md#ключи-и-резервные-копии).

## Управление сервисами

Команды ниже принимают цель `all`, `bot`, `db`, `redis`, `miniapp`, `caila` или `grafana`. Без цели CLI использует `all`.

| Команда | Действие |
| --- | --- |
| `envoy up [SERVICE]` | Запускает выбранный сервис или все настроенные сервисы. |
| `envoy restart [SERVICE]` | Перезапускает сервисы и применяет изменения конфигурации. |
| `envoy stop [SERVICE]` | Останавливает локальные сервисы с сохранением томов. |
| `envoy status [SERVICE]` | Показывает состояние выбранного сервиса. Для Mini App используйте `envoy status miniapp url`. |
| `envoy logs [SERVICE]` | Выводит журналы. У Mini App общий журнал с ботом. |

- `envoy up all --migrate` применяет миграции перед запуском. Для отдельного применения используйте `envoy migrate`, а для вывода SQL без подключения — `envoy migrate --sql`. Обе команды требуют `ENVOY_DATABASE_URL`.
- `envoy up bot --foreground` и `envoy up caila --foreground` подходят для запуска под супервизором.
- `envoy status miniapp url --telegram` дополнительно читает URL кнопки меню через Telegram Bot API.
- `envoy stop --volumes` удаляет тома для целей `all`, `db` или `grafana`. Состав удаляемых данных описан в [эксплуатации](operations.md#управление-экземпляром).

## Caila и Kubernetes

| Команда | Действие |
| --- | --- |
| `envoy caila export` | Пишет записанные запросы и ответы модели в stdout в формате JSON Lines. [Состав и хранение выгрузки](operations.md#caila-и-экспорт-запросов) |
| `envoy kube --help` | Показывает команды для Kubernetes. [Установка и управление кластером](kubernetes.md) |
