# Установка и обновление

## CLI из GitHub Releases

Команда устанавливает или обновляет Envoy до последнего стабильного релиза. Нужны `uv`, `curl` и `jq`. `uv` использует Python 3.15 и создаёт отдельное окружение для CLI.

```bash
curl -fsSL https://raw.githubusercontent.com/vladislavovichi/Envoy/main/scripts/install.sh | bash
```

Команда `envoy --help` показывает доступные подкоманды. CLI ищет `envoy.toml` и `.env` в рабочем каталоге.

1. Скопируйте [`.env.example`](../.env.example) в `.env` и задайте `ENVOY_AGENT_KEY` и `ENVOY_MASTER_KEY` (по 32 случайных байта в hex), а также `ENVOY_CAILA_API_KEY`. Секреты можно также передавать через окружение процесса. Значения из окружения имеют приоритет.
2. При необходимости скопируйте [`envoy.example.toml`](../envoy.example.toml) в `envoy.toml`. Достаточно указать параметры, которые отличаются от встроенных значений.
3. Запустите `envoy run`. Если выбран PostgreSQL, сначала выполните `envoy migrate`. Повторяйте миграцию после обновлений.

| Возможность | Настройка в `envoy.toml` | Секрет в `.env` или окружении |
| --- | --- | --- |
| PostgreSQL | `journal_store = "postgres"` | `ENVOY_DATABASE_URL`, DSN вида `postgresql+asyncpg://…` |
| Telegram | `telegram_transport = "aiogram"`, `owner_ids = [123456789]` для доступа оператора | `ENVOY_BOT_TOKEN` |
| Caila | DeepSeek V4.1 Flash подключается автоматически | `ENVOY_CAILA_API_KEY` |
| Mini App | `miniapp_port = 8080`. Раздача приложения по умолчанию слушает `127.0.0.1` | `ENVOY_BOT_TOKEN` |

Без переопределений CLI использует журнал в памяти и тестовый Telegram. Сводка запланирована на 20:00 по Москве. Mini App, протокол между агентами и платежи выключены. Mini App входит в пакет.

При обновлении удалите параметры `llm` и `llm_model` из `envoy.toml`. Остальные несекретные параметры из старого `.env` перенесите в `envoy.toml`. Используйте имена из примера TOML, а список владельцев запишите массивом чисел.

## Публикация Mini App по HTTPS

Для запуска Envoy на хосте используйте следующие настройки в `envoy.toml`.

```toml
miniapp_host = "127.0.0.1"
miniapp_port = 8080
miniapp_url = "https://envoy.77-83-87-131.sslip.io/app/"
```

Для доступа из Telegram укажите `ENVOY_BOT_TOKEN` и добавьте свой Telegram ID в `owner_ids`. При запуске из исходников соберите фронтенд командой `npm --prefix miniapp ci && npm --prefix miniapp run build`.

Запустите Envoy командой `envoy run` и подключите [`Caddyfile`](../Caddyfile) к Caddy на том же хосте. Для запуска Caddy из корня репозитория используйте `caddy run --config Caddyfile`. Направьте входящие TCP-порты 80 и 443 на Caddy для HTTPS. Caddy передаёт Envoy запросы к `/app/` и `/miniapp/`. [Документация Caddy](https://caddyserver.com/docs/quick-starts/https)

В @BotFather задайте `https://envoy.77-83-87-131.sslip.io/app/` через `/setmenubutton`. [Документация Telegram](https://core.telegram.org/bots/webapps#launching-mini-apps-from-the-menu-button)

## Образ Docker

Образ Linux x86-64 можно скачать или обновить командой `docker pull ghcr.io/vladislavovichi/envoy:latest`. Для установки конкретной версии используйте тег образа, например `v0.1.0`. Для скачивания закрытого пакета сначала выполните `docker login ghcr.io`. Публичный доступ настраивается владельцем пакета в GHCR.

Для сборки из исходников и локальной проверки см. [разработку](development.md).

При запуске образа передайте секреты через `--env-file .env`. Для переопределения настроек подключите свой TOML через `--mount type=bind,src="$(pwd)/envoy.toml",dst=/app/envoy.toml,readonly`.
