# Установка и обновление

Установите CLI из GitHub Releases для запуска Envoy на хосте или VPS. Для запуска из исходников используйте [локальный стек для разработки](development.md#локальный-стек), для кластера — [руководство по Kubernetes](kubernetes.md).

## Установка CLI

Подготовьте Bash, `uv`, `curl`, `jq` и Docker с Compose v2. Пользователю, от имени которого работает Envoy, нужен доступ к Docker. Для настройки бота понадобятся его токен, числовой Telegram ID владельца и API-ключ Caila.

Скачайте [установщик](../scripts/install.sh) и запустите его. Он берёт wheel последнего стабильного релиза, устанавливает CLI в отдельное окружение с Python 3.15 и создаёт файлы конфигурации и ключи.

```bash
curl -fsSLo envoy-install.sh \
  https://raw.githubusercontent.com/vladislavovichi/Envoy/main/scripts/install.sh
bash envoy-install.sh
cd ~/envoy
```

Чтобы выбрать другой каталог, передайте его первым аргументом установщика. Дальнейшие команды выполняйте из каталога установки. Если оболочка не находит `envoy`, используйте полный путь из вывода установщика.

```bash
envoy init db
envoy init redis
envoy init bot
envoy up all
envoy status all
```

| Команда | Результат |
| --- | --- |
| `envoy init db` | Запускает локальный PostgreSQL со случайным паролем, сохраняет `ENVOY_DATABASE_URL` и применяет миграции. При повторном запуске использует прежний том и пароль. |
| `envoy init redis` | Запускает локальный Redis с паролем и сохраняет `ENVOY_REDIS_URL`. |
| `envoy init bot` | Запрашивает недостающие данные владельца, токен бота и API-ключ Caila. Создаёт недостающие ключи и сохраняет настройки. |
| `envoy up all` | Запускает бота в фоне, его зависимости и сбор журналов. Запускает Mini App при заданных `miniapp_port` и токене бота, а Grafana — при заданном `GRAFANA_ADMIN_PASSWORD`. |

Проверьте вывод `envoy status all`, затем отправьте `/start` в личном чате с ботом. Для проверки Mini App используйте отдельную команду `envoy status miniapp url`. При сбое следуйте [таблице диагностики](operations.md#диагностика).

Локальные PostgreSQL и Redis привязаны к свободным портам на `127.0.0.1`. Для внешнего PostgreSQL задайте `ENVOY_DATABASE_URL` перед `envoy init db`. Чтобы использовать внешний Redis, задайте `ENVOY_REDIS_URL` и пропустите `envoy init redis`. Если URL Redis не задан, бот координирует обработку диалогов в памяти процесса.

## Конфигурация

Настройки Telegram, PostgreSQL, Redis и Caila, а также хранение ключей экземпляра описаны в [справочнике по конфигурации](configuration.md).

## Публикация Mini App по HTTPS

Mini App входит в релизный пакет. Чтобы открыть его в Telegram, укажите публичный HTTPS-адрес. При первичной настройке его можно передать через `envoy init bot --miniapp-url`. Чтобы изменить заданный ранее адрес, отредактируйте `envoy.toml`.

```toml
miniapp_host = "127.0.0.1"
miniapp_port = 8080
miniapp_url = "https://envoy.example.org/app/"
```

Направьте свой домен на HTTPS-прокси. Сохраните маршруты `/app/` для статики и `/miniapp/` для API. В примере Caddy работает на том же хосте. Подставьте свой домен и направьте входящие TCP-порты 80 и 443 на Caddy.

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

Команда показывает локальный HTTP-ответ, URL из конфигурации, URL запущенного процесса и адрес кнопки меню в Telegram. Проверьте публичный адрес из внешней сети и откройте Mini App через кнопку бота, чтобы проверить загрузку кабинета с авторизацией Telegram.

```bash
curl -fsS -o /dev/null https://envoy.example.org/app/
```

При старте бот обновляет меню, описание и подсказки для команд. Для своих текстов положите [`envoy.telegram.toml`](../envoy.telegram.toml) рядом с конфигурацией и перезапустите бота.

## Обновление и миграции

Перед обновлением сохраните резервную копию PostgreSQL, `.env` и `envoy.toml`. Выберите тег стабильного релиза на [GitHub Releases](https://github.com/vladislavovichi/Envoy/releases). Из каталога установки загрузите скрипт и запустите его с выбранным тегом. Режим обновления требует `flock` и `sha256sum`.

```bash
curl -fsSLo envoy-install.sh \
  https://raw.githubusercontent.com/vladislavovichi/Envoy/main/scripts/install.sh
read -r -p 'Тег релиза (vX.Y.Z): ' release_tag
bash envoy-install.sh --update "$release_tag" "$PWD"
envoy --version
```

Скрипт проверяет синтаксис TOML. При смене версии он проверяет контрольную сумму wheel, останавливает бота и Caila и устанавливает пакет. В это время бот, Mini App и Caila недоступны. Затем скрипт запускает `envoy up all --migrate` и выводит состояние сервисов. При повторном запуске для уже установленного релиза скрипт сразу переходит к проверке и запуску сервисов. После обновления проверьте `/start` и открытие Mini App в Telegram.

`envoy migrate` применяет миграции отдельно. `envoy migrate --sql` выводит SQL без подключения к БД. Для обеих команд задайте `ENVOY_DATABASE_URL`. Для автоматического обновления VPS из GitHub Actions см. [настройку деплоя](development.md#обновление-vps-из-ci).

Если вы обновляетесь с конфигурации со старыми параметрами `llm` и `llm_model`, удалите их из TOML и задайте `caila_endpoint` и `caila_model`. Несекретные параметры из старого `.env` перенесите в TOML. Используйте имена из [примера](../envoy.example.toml) и укажите `owner_ids` массивом чисел.

Дальнейшие команды управления и диагностики собраны в разделе [«Эксплуатация»](operations.md). Для настройки первой встречи откройте [руководство по Telegram](telegram.md#первая-встреча).

## Удаление Envoy

Из каталога установки с файлом `envoy.toml` выполните `envoy uninstall`.
Команда остановит локального бота, Caila и сервисы Docker, затем удалит установленный через `uv tool` CLI.
Он общий для всех развёртываний текущего пользователя. Данные и конфигурация сохранятся.

**Перед полной очисткой сделайте резервную копию базы, ключей и настроек.**
Сначала проверьте список действий без внесения изменений.

```bash
envoy uninstall --all --dry-run
```

Команда `envoy uninstall --all` также удалит контейнеры и тома Compose этого развёртывания,
каталог `.envoy`, файлы `envoy.toml`, `envoy.telegram.toml` и `.envoy-update.lock`.
Из `.env` исчезнут переменные `ENVOY_*`. Пустой файл будет удалён.
Остальные переменные, включая `GRAFANA_*`, останутся. Внешние базы данных,
ресурсы Kubernetes и общие образы Docker сохранятся.

Для автоматизации доступен флаг `--yes`, который пропускает запрос подтверждения.
