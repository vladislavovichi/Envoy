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
envoy init redis
envoy init bot
envoy up all
```

`envoy init db` генерирует пароль, запускает PostgreSQL через локальный Docker Compose и применяет миграции. Затем команда записывает `ENVOY_DATABASE_URL` в `.env`. Docker выбирает свободный порт на `127.0.0.1`. Повторный запуск использует тот же том с данными и пароль `ENVOY_LOCAL_POSTGRES_PASSWORD` из `.env`. Храните этот файл вместе с данными базы.

Для состояния обработки диалогов выполните `envoy init redis`. Команда поднимает локальный Redis с паролем на свободном порту `127.0.0.1` и записывает `ENVOY_REDIS_URL` в `.env`. После настройки `envoy up all` запускает Redis вместе с ботом. Для внешнего сервера задайте `ENVOY_REDIS_URL` вручную. Если URL отсутствует, бот координирует диалоги в памяти процесса.

Для внешнего PostgreSQL передайте `ENVOY_DATABASE_URL` через окружение. В новом каталоге можно также задать адрес в `.env` до запуска `envoy init db`.

`envoy init bot` спросит Telegram ID владельца, токен бота и API-ключ Caila, если они ещё не заданы. Команда генерирует ключи агента и шифрования и добавляет в `envoy.toml` параметры `caila_endpoint` и `caila_model`, если они отсутствуют. Повторный запуск сохраняет заданные значения. Секреты хранятся в `.env` с правами `0600`. Переменные окружения имеют приоритет над `.env`.

Для старого `.env` с заглушками вместо ключей используйте `envoy init bot --replace-invalid-keys`. Команда заменяет некорректные ключи из файла. Если экземпляр уже использовался и ключи были повреждены, сначала восстановите их из резервной копии.

`envoy up all` запускает бота в фоне, его зависимости и сбор журналов. Если заданы `miniapp_port` и `ENVOY_BOT_TOKEN`, бот также запускает HTTP-сервер Mini App. Grafana входит в общий запуск, если задан `GRAFANA_ADMIN_PASSWORD`. Управляйте экземпляром из того же каталога.

```bash
envoy status bot
envoy status db
envoy status redis
envoy logs db
envoy logs redis
envoy logs bot
envoy restart bot
envoy stop all
```

`up`, `stop`, `restart`, `status` и `logs` принимают цель `all`, `bot`, `db`, `redis`, `caila`, `miniapp` или `grafana`. По умолчанию используется `all`. `envoy logs db` выводит последние 100 строк журнала локальной БД. `envoy logs redis` выводит последние 100 строк журнала локального Redis. Для внешней БД используйте её собственные средства просмотра журналов. `envoy logs bot` читает журнал из `.envoy/bot.log`.

`envoy restart bot` перезапускает фонового бота с текущими настройками. `envoy stop all` останавливает локальные сервисы и сохраняет тома. `envoy stop db -v` удаляет том локального PostgreSQL, а `envoy stop grafana -v` удаляет том Grafana. `envoy stop all -v` удаляет также тома Loki и Alloy. Файлы `.env` и журналы в `.envoy` сохраняются. После удаления тома PostgreSQL запустите `envoy init db` или `envoy up all --migrate`, чтобы создать схему заново.

`envoy up all --migrate` и `envoy restart bot --migrate` обновляют схему PostgreSQL перед запуском бота. Отдельная команда `envoy migrate` использует только `ENVOY_DATABASE_URL`. При обновлении выполните `envoy stop all`, установите релиз и запустите `envoy up all --migrate`. Для запуска под супервизором используйте `envoy up bot --foreground` с уже доступной БД.

| Возможность | Настройка в `envoy.toml` | Секрет в `.env` или окружении |
| --- | --- | --- |
| PostgreSQL | `journal_store = "postgres"` | `ENVOY_DATABASE_URL`, DSN вида `postgresql://…` или `postgresql+asyncpg://…` |
| Telegram | `telegram_transport = "aiogram"`, `owner_ids = [123456789]` для доступа оператора | `ENVOY_BOT_TOKEN` |
| Caila | `caila_endpoint` — полный URL для chat completions, `caila_model` — идентификатор модели (`claude-haiku-5-5` по умолчанию) | `ENVOY_CAILA_API_KEY` |
| Mini App | `miniapp_port = 8080`. Раздача приложения по умолчанию слушает `127.0.0.1` | `ENVOY_BOT_TOKEN` |

Сгенерированный [`envoy.toml`](../envoy.example.toml) включает PostgreSQL, Telegram и Mini App на `127.0.0.1:8080`. Сводка запланирована на 20:00 по Москве. Протокол между агентами и платежи выключены. Mini App входит в пакет.

При обновлении удалите параметры `llm` и `llm_model` из `envoy.toml`. Остальные несекретные параметры из старого `.env` перенесите в `envoy.toml`. Используйте имена из примера TOML, а список владельцев запишите массивом чисел.

## Сервис Caila и выгрузка трафика

Бот обращается к сервису через локальный Unix-сокет. Сервис записывает полные тела запросов и ответов Envoy в `.envoy/caila.sqlite3`, в том числе промпты, ответы модели и данные об использовании токенов, когда их возвращает Caila. В записи есть время начала, длительность, HTTP-статус провайдера и ошибка транспорта, если она возникла. Ключ Caila передаётся только в заголовке запроса к провайдеру. Этот заголовок отсутствует в журнале.

Записи хранятся 15 дней с момента начала запроса. Caila удаляет просроченные записи при запуске и затем каждый час, даже без новых запросов. При выгрузке из остановленного сервиса тоже доступны только записи за последние 15 дней.

```bash
envoy up caila
envoy status caila
envoy logs caila
envoy caila export > caila-traffic.jsonl
```

`envoy caila export` выдаёт одну JSON-строку на запрос. Поля `request` и `response` содержат исходный текст или объект `base64` для двоичного тела. Данные о токенах из успешных ответов можно вывести командой `envoy caila export | jq 'select(.status == 200) | .response | fromjson? | .usage'`. Если ответ ещё не получен или сервис остановился во время запроса, у записи может отсутствовать статус ответа. Экспорт доступен и после остановки сервиса. SQLite-файл имеет права `0600`. Экспорт содержит тексты переписки, поэтому храните его с соответствующими правами доступа.

После изменения `caila_endpoint` или `ENVOY_CAILA_API_KEY` выполните `envoy restart caila`. После изменения `caila_model` выполните `envoy restart bot`. Для запуска сервиса под супервизором используйте `envoy up caila --foreground` из того же каталога, где запускается бот.

## Публикация Mini App по HTTPS

При первичной настройке задайте публичный адрес командой `envoy init bot --miniapp-url https://envoy.77-83-87-131.sslip.io/app/`. Для смены ранее заданного адреса отредактируйте `miniapp_url` в `envoy.toml`. Для Caddy на том же хосте используйте следующие настройки.

```toml
miniapp_host = "127.0.0.1"
miniapp_port = 8080
miniapp_url = "https://envoy.77-83-87-131.sslip.io/app/"
```

Для доступа из Telegram укажите `ENVOY_BOT_TOKEN` и добавьте свой Telegram ID в `owner_ids`. При запуске из исходников соберите фронтенд командой `npm --prefix miniapp ci && npm --prefix miniapp run build`.

Для управления Mini App используйте команды из каталога установки.

```bash
envoy up miniapp
envoy status miniapp url
envoy logs miniapp
envoy restart miniapp
envoy stop miniapp
```

`up miniapp` проверяет настройки и файлы фронтенда. `restart miniapp` перезапускает общий процесс, чтобы применить изменения. `stop miniapp` перезапускает работающего бота с выключенным HTTP-сервером Mini App. Чтобы снова включить Mini App, выполните `envoy up miniapp`. `logs miniapp` читает общий журнал процесса бота.

`envoy status miniapp url` показывает локальный HTTP-адрес, ответ маршрута `/app/`, публичный `miniapp_url` из файла и ссылку, с которой запущен фоновый бот. Добавьте `--telegram`, чтобы прочитать стандартную кнопку меню через Telegram Bot API и сравнить её адрес со ссылкой Envoy. Локальная проверка охватывает HTTP-сервер Envoy. Доступ через публичный HTTPS проверяется по адресу из отдельной сети.

Подключите [`Caddyfile`](../Caddyfile) к Caddy на том же хосте. Для запуска Caddy из корня репозитория используйте `caddy run --config Caddyfile`. Направьте входящие TCP-порты 80 и 443 на Caddy для HTTPS. Caddy передаёт Envoy запросы к `/app/` и `/miniapp/`. [Документация Caddy](https://caddyserver.com/docs/quick-starts/https)

При запуске Envoy публикует в Telegram описание бота и подсказки команд для личных чатов. Если задан `miniapp_url`, Envoy также обновляет адрес стандартной кнопки меню. После изменения URL выполните `envoy restart miniapp`, затем проверьте адрес через `envoy status miniapp url --telegram`. Ошибки обновления можно посмотреть через `envoy logs bot`.

Редактируйте `envoy.telegram.toml` рядом с `envoy.toml`. Из него Envoy берёт описание бота (`description`), подпись кнопки (`menu_text`) и весь список подсказок (`[commands]`). Если файла в каталоге запуска нет, Envoy использует версию из установленного пакета. Изменения вступают в силу после перезапуска бота. [Файл метаданных](../envoy.telegram.toml)

## Образ Docker

Образ Linux x86-64 можно скачать или обновить командой `docker pull ghcr.io/vladislavovichi/envoy:latest`. Для установки конкретной версии используйте тег образа, например `v0.1.0`. Для скачивания закрытого пакета сначала выполните `docker login ghcr.io`. Публичный доступ настраивается владельцем пакета в GHCR.

Для сборки из исходников и локальной проверки см. [разработку](development.md).

При запуске образа передайте секреты через `--env-file .env`. Для переопределения настроек подключите свой TOML через `--mount type=bind,src="$(pwd)/envoy.toml",dst=/app/envoy.toml,readonly`.

При запуске контейнера без Compose подключите именованный том к `/app/.envoy`, чтобы сохранить историю Caila при замене контейнера.
