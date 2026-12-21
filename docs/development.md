# Разработка

Для Python используйте 3.15 и Poetry 2.4.1. Для Mini App в CI используется Node.js 24.14.1 с npm. Для локального стека и тестов с PostgreSQL нужен Docker Engine с Compose v2. Тесту сценария обновления нужен `python3` версии 3.11 или новее в `PATH` для разбора TOML.

## Подготовка окружения

Выполните из корня репозитория.

```bash
poetry env use 3.15
poetry check --lock
poetry install
poetry run envoy --help
```

Команда `poetry run envoy` использует текущий checkout. Для развёртывания из опубликованного wheel см. [установку CLI](installation.md).

## Локальные проверки

Для полного прогона Python используйте `make test`. Команды для TypeScript и Vite собраны в разделе [Mini App и пакеты](#mini-app-и-пакеты).

| Команда | Что проверяет |
| --- | --- |
| `make check` | Black, Ruff, mypy в строгом режиме и контракты импорта |
| `make test` | Статические проверки, полный локальный pytest и пороги покрытия |
| `poetry run pytest tests/unit --no-cov` | Быстрый прогон модульных тестов |
| `make test-federation` | Два независимых оператора, сбои доставки, приватное сравнение, залог и споры |
| `make compose-check` | Конфигурации Compose. Требуется подготовленный `.env`. |
| `bash scripts/check_update.sh` | Порядок обновления VPS на тестовых командах без обращения к серверу |

Testcontainers поднимает временный PostgreSQL. Сквозной тест федерации использует две базы и локальный тестовый Bot API. Для остальных тестов БД можно передать `ENVOY_TEST_DATABASE_URL` с адресом отдельной тестовой базы. Фикстура проверяет отличие от рабочих DSN, а схему создаёт Alembic. Проверка соответствия моделей миграциям запускается отдельно в CI.

### Покрытие и внешние сервисы

Покрытие ядра проверяется для `journal`, `crypto`, `engine`, `protocol`, `privacy`, `execution` и `payments`. `make coverage` проверяет суммарный порог 90% и отдельно требует 90% покрытия веток для каждого из этих пакетов. Тесты с реальным LLM выделены маркером `live_llm` и запускаются отдельным [ночным процессом CI](../.github/workflows/redteam-nightly.yml).

`poetry run python -m envoy.telegram.dependencies --refresh` обновляет фикстуру методов Bot API в `tests/fixtures/bot_api_methods.json`. Для этого нужен доступ к Telegram Bot API. Обычные тесты используют сохранённую фикстуру.

### Модель протокола

Запустите из корня проекта обе конфигурации TLC. CI использует TLC v1.7.4 и Java 21.

```bash
java -jar tla2tools.jar -config formal/Negotiation.cfg formal/Negotiation.tla
java -jar tla2tools.jar -config formal/NegotiationLive.cfg formal/Negotiation.tla
```

Версия TLC, URL артефакта и ожидаемая контрольная сумма заданы в [workflow CI](../.github/workflows/ci.yml).

## Локальный стек

```bash
python3 scripts/create_test_env.py
```

Генератор создаёт `.env` со случайными ключами и правами `0600`. Существующий файл сохраняется. Добавьте `ENVOY_CAILA_API_KEY` для прокси Caila, затем запустите стек.

```bash
make up
make down
```

`make up` собирает образ, запускает PostgreSQL, Redis и Caila, применяет миграции, затем запускает приложение и сбор метрик и журналов. [Профиль Docker](../docker/envoy.toml) использует PostgreSQL и тестовый Telegram-транспорт. Для реального Telegram задайте `telegram_transport = "aiogram"`, токен в `.env` и остальные параметры по [примеру TOML](../envoy.example.toml). Для отдельного применения миграций используется `make migrate`.

Compose создаёт PostgreSQL с пользователем `envoy` и базой `envoy_phase0`. Пароль хранится в томе `postgres-password`. В dev-профиле PostgreSQL доступен на `127.0.0.1:5433`. Для обновления старого тома передайте прежний `ENVOY_POSTGRES_PASSWORD` при первом запуске. Для внешней базы можно задать явный `ENVOY_DATABASE_URL`. Redis доступен во внутренней сети Compose, а для внешнего экземпляра можно задать `ENVOY_REDIS_URL`.

`make down` сохраняет тома базы, пароля и трафика Caila. Для выгрузки запросов из работающего стека используйте команду ниже. Подробности о составе выгрузки и настройках мониторинга приведены в [руководстве по эксплуатации](operations.md).

```bash
docker compose --project-directory . -f docker/compose.yaml exec -T caila envoy caila export
```

При ручном запуске образа передайте секреты через `--env-file .env` и смонтируйте конфигурацию в `/app/envoy.toml` для чтения. Для сохранения трафика Caila при замене контейнера подключите том к `/app/.envoy`. Образ запускается от пользователя `envoy`. Текущий релизный CI публикует Python-пакеты в GitHub Releases. Образ собирается из [Dockerfile](../docker/Dockerfile).

## Mini App и пакеты

```bash
npm --prefix miniapp ci
npm --prefix miniapp test
npm --prefix miniapp run build
```

Сборка проверяет TypeScript и создаёт `miniapp/dist`, который подхватывает запущенный из репозитория Envoy. Пользовательские файлы можно указать через `miniapp_static`. Чтобы собрать wheel и sdist с Mini App, после установки зависимостей используйте `make dist`. Команда собирает фронтенд в `src/envoy/_miniapp`, затем упаковывает его вместе с Python-кодом и ресурсами мониторинга.

## Выпуск релиза

1. Установите нужную версию в `pyproject.toml`.
2. После слияния в `main` поставьте тег `vX.Y.Z` на коммит релиза. Например, для версии `0.2.0` используйте `git tag -a v0.2.0 -m "Envoy 0.2.0"` и `git push origin v0.2.0`.
3. После прохождения CI проверьте wheel, исходный архив и `SHA256SUMS` в [GitHub Releases](https://github.com/vladislavovichi/Envoy/releases).

CI сверяет версию и тег, проверяет Mini App, модель TLC и Compose. Он устанавливает собранные wheel и sdist в чистые окружения и проверяет CLI, SQL миграций и ресурсы. Для wheel выполняется дополнительная проверка с локальными сервисами. Изменения только в документации исключены из обычных запусков CI на ветке и в pull request.

### Обновление VPS из CI

Создайте GitHub Environment `production`. SSH-пользователь должен совпадать с пользователем, от имени которого установлен Envoy. На VPS нужны доступ к Docker и команды `uv`, `curl`, `jq`, `flock` и `sha256sum`.

| Где задать | Имя | Значение |
| --- | --- | --- |
| Переменная репозитория | `ENVOY_DEPLOY_ENABLED` | `true` включает деплой при публикации последнего стабильного релиза |
| Переменная `production` | `VPS_HOST` | DNS-имя или IP хоста SSH |
| Переменная `production` | `VPS_USER` | Пользователь с установленным Envoy |
| Переменная `production` | `VPS_ENVOY_DIR` | Абсолютный путь установки, если отличается от `~/envoy` |
| Секрет `production` | `VPS_SSH_KEY` | Полное содержимое приватного SSH-ключа без парольной фразы. Публичный ключ добавляется в `authorized_keys` пользователя VPS. |
| Секрет `production` | `VPS_KNOWN_HOSTS` | Проверенная запись `known_hosts` для `VPS_HOST` |

Задача **Deploy to VPS** обновляет установку на Docker Compose. Она запускает на сервере установщик с `--update`, точным тегом и каталогом установки. Скрипт берёт блокировку и проверяет синтаксис `envoy.toml`. При смене версии он скачивает wheel, проверяет SHA-256, останавливает бота и Caila и устанавливает пакет. В это время бот, Mini App и Caila недоступны. Затем скрипт выполняет `envoy up all --migrate` и `envoy status all`. Если пакет уже установлен, повторный запуск задачи сразу переходит к проверке и запуску сервисов. Compose пересоздаёт контейнеры при изменении их конфигурации или образов. При пересоздании Redis данные в памяти теряются. [Установщик](../scripts/install.sh)

Установка и обновление Kubernetes выполняются вручную. [Руководство по Kubernetes](kubernetes.md)
