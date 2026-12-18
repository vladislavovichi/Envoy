# Установка и обновление

CLI из GitHub Releases подходит для запуска Envoy на хосте или VPS. Для сборки образа и запуска тестового стека используйте [руководство по разработке](development.md).

## Установка CLI

Установите Bash, `uv`, `curl`, `jq` и Docker с Compose v2. Подготовьте токен бота, числовой Telegram ID владельца и API-ключ Caila.

```bash
curl -fsSL https://raw.githubusercontent.com/vladislavovichi/Envoy/main/scripts/install.sh | bash
cd ~/envoy
envoy init db
envoy init redis
envoy init bot
envoy up all
envoy status all
```

Установщик берёт wheel последнего стабильного релиза, устанавливает CLI в отдельное окружение с Python 3.15 и создаёт файлы конфигурации и ключи. Для другого каталога передайте его после `bash -s --`. Если `envoy` отсутствует в `PATH`, используйте полный путь из вывода установщика. Выполняйте дальнейшие команды из каталога установки.

| Команда | Результат |
| --- | --- |
| `envoy init db` | Запускает локальный PostgreSQL со случайным паролем, сохраняет `ENVOY_DATABASE_URL` и применяет миграции. При повторном запуске использует прежний том и пароль. |
| `envoy init redis` | Запускает локальный Redis с паролем и сохраняет `ENVOY_REDIS_URL`. |
| `envoy init bot` | Запрашивает недостающие данные владельца, токен бота и API-ключ Caila. Создаёт недостающие ключи и сохраняет заданные настройки. |
| `envoy up all` | Запускает бота в фоне, его зависимости и сбор журналов. При заданных `miniapp_port` и токене бота поднимает Mini App. При заданном `GRAFANA_ADMIN_PASSWORD` запускает Grafana. |

Локальные PostgreSQL и Redis привязаны к свободным портам на `127.0.0.1`. Для внешнего PostgreSQL задайте `ENVOY_DATABASE_URL` перед `envoy init db`. Чтобы использовать внешний Redis, задайте `ENVOY_REDIS_URL` и пропустите `envoy init redis`. Без URL бот координирует обработку диалогов в памяти процесса.

## Конфигурация

Секреты задаются в [`.env`](../.env.example) или через окружение. Переменные окружения имеют приоритет над файлом. CLI сохраняет сгенерированный `.env` с правами `0600`. Параметры приложения задаются в [`envoy.toml`](../envoy.example.toml). В сгенерированном TOML включены PostgreSQL и Telegram, Mini App слушает `127.0.0.1:8080`, а сводка запланирована на 20:00 по Москве.

| Область | Параметры TOML | Переменные окружения или `.env` |
| --- | --- | --- |
| Telegram | `telegram_transport = "aiogram"`, `owner_ids = [123456789]` | `ENVOY_BOT_TOKEN` |
| PostgreSQL | `journal_store = "postgres"` | `ENVOY_DATABASE_URL` в формате `postgresql://…` или `postgresql+asyncpg://…` |
| Redis | | `ENVOY_REDIS_URL` |
| Ключи экземпляра | | `ENVOY_AGENT_KEY` для подписи и `ENVOY_MASTER_KEY` для шифрования |
| Caila | `caila_endpoint` с полным URL chat completions, `caila_model` с идентификатором модели | `ENVOY_CAILA_API_KEY` |
| Mini App | `miniapp_host`, `miniapp_port`, `miniapp_url` | |
| Агентский протокол и платежи | `agent_protocol = false` и `payment_provider = "disabled"` по умолчанию | |

Администратор может сменить модель в Mini App через **Админ-панель → Настройки бота → Модель Caila**. Выбор действует для новых запросов сразу и сохраняется в PostgreSQL. Модель из `caila_model` всегда доступна и используется, если сохранённая модель удалена из списка.

Список моделей задаётся в `envoy.toml`. Если `caila_models` отсутствует, доступны Claude Haiku 5.5, GPT-6.1 Terra, DeepSeek Flash и Qwen 4 35B A3B. Поле `provider` задаёт заголовок `X-Mlp-Provider` и авторизацию Bearer для выбранной модели. Для всех моделей используется один `ENVOY_CAILA_API_KEY`. После редактирования списка перезапустите бота.

```toml
caila_models."claude-haiku-5-5" = { provider = "anthropic" }
caila_models."gpt-6.1-terra" = { provider = "openai" }
caila_models."deepseek-flash" = { provider = "deepseek" }
caila_models."qwen/qwen4-35b-a3b" = { provider = "openrouter" }
```

Храните резервную копию `.env` с резервной копией базы. В `.env` находятся ключи экземпляра и пароль локального PostgreSQL. Для шаблонных конфигураций с некорректными ключами есть `envoy init bot --replace-invalid-keys`. Если экземпляр уже использовался, восстановите прежние ключи из резервной копии.

## Публикация Mini App по HTTPS

Mini App входит в релизный пакет. Чтобы открыть его в Telegram, укажите публичный HTTPS-адрес. При первичной настройке его можно передать через `envoy init bot --miniapp-url`. Чтобы изменить заданный ранее адрес, отредактируйте `envoy.toml`.

```toml
miniapp_host = "127.0.0.1"
miniapp_port = 8080
miniapp_url = "https://envoy.example.org/app/"
```

Направьте свой домен на HTTPS-прокси. Прокси должен передавать `/app/` со статикой и `/miniapp/` с API. Для Caddy на том же хосте достаточно такого блока. Замените домен на свой и направьте входящие TCP-порты 80 и 443 на Caddy.

```caddyfile
envoy.example.org {
    reverse_proxy 127.0.0.1:8080
}
```

Для запуска Mini App в контейнере задайте `miniapp_host = "0.0.0.0"` и направьте прокси на порт контейнера. При запуске Python из репозитория сначала [соберите фронтенд](development.md#mini-app-и-пакеты).

```bash
envoy restart miniapp
envoy status miniapp url --telegram
```

Команда показывает локальный HTTP-ответ, URL в TOML, адрес работающего процесса и кнопку меню в Telegram. Публичный HTTPS проверьте из внешней сети, затем откройте Mini App через кнопку бота в Telegram. При старте бот обновляет меню, описание и подсказки для команд. Для своих текстов положите [`envoy.telegram.toml`](../envoy.telegram.toml) рядом с конфигурацией и перезапустите бота.

## Обновление и миграции

Из каталога установки остановите бота и прокси Caila, установите последний стабильный релиз и запустите Envoy с миграциями.

```bash
envoy stop bot
envoy stop caila
curl -fsSL https://raw.githubusercontent.com/vladislavovichi/Envoy/main/scripts/install.sh | bash -s -- "$PWD"
envoy up all --migrate
envoy status all
```

`envoy migrate` применяет миграции отдельно и берёт адрес из `ENVOY_DATABASE_URL`. `envoy migrate --sql` выводит SQL миграций. Для автоматического обновления VPS из GitHub Actions см. [настройку деплоя](development.md#обновление-vps-из-ci).

Если вы обновляетесь с конфигурации со старыми параметрами `llm` и `llm_model`, удалите их из TOML и задайте `caila_endpoint` и `caila_model`. Несекретные параметры из старого `.env` перенесите в TOML. Используйте имена из [примера](../envoy.example.toml) и укажите `owner_ids` массивом чисел.

Дальнейшие команды управления и диагностики собраны в разделе [«Эксплуатация»](operations.md). Для настройки первой встречи откройте [руководство по Telegram](telegram.md#первая-встреча).
