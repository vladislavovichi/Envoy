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

`envoy init db` генерирует пароль, запускает PostgreSQL через локальный Docker Compose и применяет миграции. Затем команда записывает `ENVOY_DATABASE_URL` в `.env`. Docker выбирает свободный порт на `127.0.0.1`. Повторный запуск использует тот же том с данными и пароль `ENVOY_LOCAL_POSTGRES_PASSWORD` из `.env`. Храните этот файл вместе с данными базы.

Для внешнего PostgreSQL передайте `ENVOY_DATABASE_URL` через окружение. В новом каталоге можно также задать адрес в `.env` до запуска `envoy init db`.

`envoy init bot` спросит Telegram ID владельца, токен бота и API-ключ Caila, если они ещё не заданы. Команда генерирует ключи агента и шифрования, а повторный запуск сохраняет заданные значения. Секреты хранятся в `.env` с правами `0600`. Переменные окружения имеют приоритет над `.env`.

Для старого `.env` с заглушками вместо ключей используйте `envoy init bot --replace-invalid-keys`. Команда заменяет некорректные ключи из файла. Если экземпляр уже использовался и ключи были повреждены, сначала восстановите их из резервной копии.

`envoy run` запускает локальный PostgreSQL и бота в фоне. Управляйте экземпляром из того же каталога.

```bash
envoy status
envoy logs db
envoy logs bot
```

`envoy status` показывает состояние бота и локального контейнера PostgreSQL. `envoy logs db` выводит последние 100 строк журнала локальной БД. Для внешней БД используйте её собственные средства просмотра журналов. `envoy logs bot` читает журнал из `.envoy/bot.log`.

`envoy run --migrate` обновляет схему PostgreSQL перед запуском бота. Отдельная команда `envoy migrate` использует только `ENVOY_DATABASE_URL`. При обновлении остановите бота командой `kill PID` с PID из `envoy status`, установите релиз и запустите `envoy run --migrate`. Для запуска под супервизором используйте `envoy run --foreground` с уже доступной БД.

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
