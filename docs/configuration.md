# Конфигурация

CLI читает файлы из текущего каталога. Выполняйте команды из [каталога установки](installation.md#установка-cli).

## Файлы и параметры

Секреты задаются в `.env` по примеру из репозитория или через окружение. Переменные окружения имеют приоритет над файлом. CLI сохраняет сгенерированный `.env` с правами `0600`. Параметры приложения задаются в `envoy.toml`. Сгенерированный TOML включает PostgreSQL и Telegram, задаёт адрес Mini App `127.0.0.1:8080` и планирует сводку на 20:00 по Москве. [Примеры TOML](../envoy.example.toml) и [переменных окружения](../.env.example)

| Область | Параметры TOML | Переменные окружения или `.env` |
| --- | --- | --- |
| Telegram | `telegram_transport = "aiogram"`, `owner_ids = [123456789]` | `ENVOY_BOT_TOKEN` |
| PostgreSQL | `journal_store = "postgres"` | `ENVOY_DATABASE_URL` в формате `postgresql://…` или `postgresql+asyncpg://…` |
| Redis | — | `ENVOY_REDIS_URL` |
| Ключи экземпляра | — | `ENVOY_AGENT_KEY` для подписи и `ENVOY_MASTER_KEY` для шифрования |
| Caila | `caila_endpoint` с полным URL chat completions, `caila_model` с идентификатором модели | `ENVOY_CAILA_API_KEY` |
| Интерфейс владельца | `owner_view = "widget"` по умолчанию, `owner_view = "text"` для текстовых карточек | — |
| Mini App | `miniapp_host`, `miniapp_port`, `miniapp_url` | — |
| Агентский протокол и платежи | `agent_protocol = false` и `payment_provider = "disabled"` по умолчанию | — |

Виджеты отправляются автоматически при согласовании, подтверждении и выводе сводки. При отклонении отправки виджета бот использует текстовую карточку подтверждения или сводку. Явное значение `owner_view = "text"` в существующем файле сохраняет текстовый режим. После изменения настройки перезапустите бота.

## Модели Caila

Администратор может сменить модель в Mini App через **Админ-панель → Настройки бота → Модель Caila**. Выбор действует для новых запросов сразу и сохраняется в PostgreSQL. Модель из `caila_model` всегда доступна и используется, если сохранённая модель удалена из списка.

Список моделей задаётся в `envoy.toml`. Если `caila_models` отсутствует, CLI использует встроенный каталог. Поле `provider` задаёт заголовок `X-Mlp-Provider` и авторизацию Bearer для выбранной модели. Для всех моделей используется один `ENVOY_CAILA_API_KEY`. Задайте модели в таком формате и перезапустите бота.

```toml
caila_models."claude-haiku-5-5" = { provider = "anthropic" }
caila_models."gpt-6.1-terra" = { provider = "openai" }
caila_models."deepseek-flash" = { provider = "deepseek" }
caila_models."qwen/qwen4-35b-a3b" = { provider = "openrouter" }
```

## Ключи и резервные копии

Храните резервную копию `.env` с резервной копией базы. В `.env` находятся ключи экземпляра и пароль локального PostgreSQL. Для шаблонных конфигураций с некорректными ключами есть `envoy init bot --replace-invalid-keys`. Если экземпляр уже использовался, восстановите прежние ключи из резервной копии.
