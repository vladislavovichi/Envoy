# Установка и обновление

## CLI из GitHub Releases

Команда устанавливает или обновляет Envoy до последнего стабильного релиза и готовит каталог `~/envoy`. Нужны `uv`, `curl` и `jq`. `uv` использует Python 3.15 и создаёт отдельное окружение для CLI.

```bash
curl -fsSL https://raw.githubusercontent.com/vladislavovichi/Envoy/main/scripts/install.sh | bash
```

Для установки в другой каталог передайте его после `bash -s --`, например `bash -s -- /srv/envoy`. Установщик выводит путь к каталогу и команды запуска с полным путём к CLI.

Запустите из каталога установки.

```bash
cd ~/envoy
envoy init db
envoy init bot
envoy run
```

`envoy init db` использует `ENVOY_DATABASE_URL` из окружения или `.env`. Если адрес ещё не задан, команда запросит его и сохранит в `.env` после успешной настройки. Укажите адрес работающего сервера PostgreSQL с именем базы в пути, например `postgresql://envoy@localhost/envoy`. Если базы ещё нет, роли нужны право `CREATEDB` и доступ к служебной базе `postgres`. Команда применяет миграции и к новой, и к существующей базе. Флаг `--no-input` требует заранее задать адрес.

`envoy init bot` спросит Telegram ID владельца, токен бота и API-ключ Caila, если они ещё не заданы. Команда генерирует ключи агента и шифрования, а повторный запуск сохраняет заданные значения. Секреты хранятся в `.env` с правами `0600`. Переменные окружения имеют приоритет над `.env`.

Для старого `.env` с заглушками вместо ключей используйте `envoy init bot --replace-invalid-keys`. Команда заменяет некорректные ключи из файла. Если экземпляр уже использовался и ключи были повреждены, сначала восстановите их из резервной копии.

`envoy run --migrate` обновляет схему PostgreSQL перед запуском. Отдельная команда `envoy migrate` использует только `ENVOY_DATABASE_URL`. При обновлении установите новый релиз тем же установщиком и снова запустите службу с миграцией.

| Возможность | Настройка в `envoy.toml` | Секрет в `.env` или окружении |
| --- | --- | --- |
| PostgreSQL | `journal_store = "postgres"` | `ENVOY_DATABASE_URL`, DSN вида `postgresql://…` или `postgresql+asyncpg://…` |
| Telegram | `telegram_transport = "aiogram"`, `owner_ids = [123456789]` для доступа оператора | `ENVOY_BOT_TOKEN` |
| Caila | DeepSeek V4.1 Flash подключается автоматически | `ENVOY_CAILA_API_KEY` |
| Mini App | `miniapp_port = 8080`. Раздача приложения по умолчанию слушает `127.0.0.1` | `ENVOY_BOT_TOKEN` |

Сгенерированный [`envoy.toml`](../envoy.example.toml) включает PostgreSQL, Telegram и Mini App на `127.0.0.1:8080`. Сводка запланирована на 20:00 по Москве. Протокол между агентами и платежи выключены. Mini App входит в пакет.

При обновлении удалите параметры `llm` и `llm_model` из `envoy.toml`. Остальные несекретные параметры из старого `.env` перенесите в `envoy.toml`. Используйте имена из примера TOML, а список владельцев запишите массивом чисел.

## Публикация Mini App по HTTPS

При первичной настройке задайте публичный адрес командой `envoy init bot --miniapp-url https://envoy.77-83-87-131.sslip.io/app/`. Для смены ранее заданного адреса отредактируйте `miniapp_url` в `envoy.toml`. Для Caddy на том же хосте используйте следующие настройки.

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
