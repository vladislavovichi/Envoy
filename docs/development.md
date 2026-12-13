# Разработка

## Запуск из репозитория

Нужны Docker Engine с Compose v2 и Python 3.15. Скрипт создаёт `.env` со случайными ключами агента и шифрования. После генерации добавьте в `.env` свой `ENVOY_CAILA_API_KEY` перед запуском `make up`.

```bash
python3 scripts/create_test_env.py
```

```bash
make up
make down
```

Генератор сохраняет существующий `.env` и создаёт новый файл с доступом только для владельца. Для ручной настройки используйте [`.env.example`](../.env.example). Файл `.env` исключён из git и образов.

Compose монтирует [`docker/envoy.toml`](../docker/envoy.toml) в контейнеры приложения, миграций и Caila. Этот профиль использует PostgreSQL, тестовый Telegram и Caila. Добавляйте настройки приложения по [примеру TOML](../envoy.example.toml).

В [`docker/compose.yaml`](../docker/compose.yaml) заданы сервис `postgres`, пользователь `envoy` и база `envoy_phase0`. При первом запуске Compose создаёт случайный пароль в томе `postgres-password`. Приложение и миграции собирают URL автоматически и подключаются к `postgres:5432`. [Локальный профиль Compose](../docker/compose.dev.yaml) публикует PostgreSQL на `127.0.0.1:5433`. Команда `make down` сохраняет тома базы и пароля.

Если база уже создана старой версией Compose, при первом запуске обновлённого стека сохраните прежний `ENVOY_POSTGRES_PASSWORD` в `.env`, чтобы перенести его в том. После успешного запуска удалите обе переменные PostgreSQL из `.env` для встроенной базы. Явный `ENVOY_DATABASE_URL` по-прежнему поддерживается для собственной настройки подключения.

Compose запускает Redis во внутренней сети на порту 6379. Бот использует его для согласования обработки и остановки диалогов. Ключи операций имеют срок жизни, а журнал переговоров хранится в PostgreSQL. Для своего сервера задайте `ENVOY_REDIS_URL` в `.env`.

`make up` запускает PostgreSQL, Redis и Caila, применяет миграции и запускает приложение. Compose хранит журнал трафика в томе `caila-data`. Для выгрузки используйте `docker compose --project-directory . -f docker/compose.yaml exec -T caila envoy caila export`. Команда `make down` сохраняет журнал. `make migrate` применяет миграции отдельно. Образ `runtime` содержит рабочие зависимости и запускается без root.

## Локальные проверки

Для запуска проверок нужны Python 3.15, Poetry 2.4.1 и доступ к Docker Engine.

```bash
poetry install
make test
```

`make test` выполняет статические проверки, запускает pytest и проверяет пороги покрытия. Для отдельного прогона федерации используйте `make test-federation`.

Testcontainers запускает временный PostgreSQL для тестов БД и два независимых экземпляра для федерации. Тестовые контейнеры удаляются после прогона. Для остальных тестов БД можно явно задать `ENVOY_TEST_DATABASE_URL` в окружении. Фикстура проверит, что эта БД отличается от рабочей по адресу или имени. Схему создают миграции Alembic.

Команда `poetry run python -m envoy.telegram.dependencies --refresh` обновляет фикстуру методов Telegram. CI читает сохранённую копию без сети. Источник схемы — [официальный Bot API](https://core.telegram.org/bots/api).

## Выпуск релиза

Версия в `pyproject.toml` должна совпадать с тегом без префикса `v`. После слияния изменений в `main` поставьте тег на коммит релиза и отправьте его.

```bash
git tag -a v0.1.0 -m "Envoy 0.1.0"
git push origin v0.1.0
```

После прохождения CI в [GitHub Releases](https://github.com/vladislavovichi/Envoy/releases) появятся wheel, исходный архив и файл `SHA256SUMS`. CI проверяет установленный wheel с локальными сервисами Docker Compose. Образ Envoy собирается только при локальной разработке через `make up`.

### Обновление VPS из CI

Для установки через `scripts/install.sh` настройте GitHub Environment `production` в разделе **Settings → Environments**. Используйте SSH-пользователя, от имени которого установлен и запущен Envoy. Его окружению нужны доступ к Docker и команды `uv`, `curl`, `jq`, `flock` и `sha256sum`.

| Где задать | Имя | Значение |
| --- | --- | --- |
| Переменная окружения `production` | `VPS_HOST` | DNS-имя или IP VPS с SSH на порту 22 |
| Переменная окружения `production` | `VPS_USER` | Пользователь с установленным Envoy |
| Переменная окружения `production` | `VPS_ENVOY_DIR` | Абсолютный путь к каталогу установки, если он отличается от `~/envoy` |
| Секрет окружения `production` | `VPS_SSH_KEY` | Полное многострочное содержимое файла приватного SSH-ключа без парольной фразы. Добавьте его публичную часть в `~/.ssh/authorized_keys` пользователя VPS |
| Секрет окружения `production` | `VPS_KNOWN_HOSTS` | Строка `known_hosts` с адресом из `VPS_HOST` и публичным ключом хоста, проверенным через консоль VPS |
| Переменная репозитория в **Settings → Secrets and variables → Actions → Variables** | `ENVOY_DEPLOY_ENABLED` | `true` включает деплой после публикации релиза |

После публикации последнего стабильного релиза job **Deploy to VPS** скачает wheel этого тега на сервере и проверит SHA-256. Затем он выполнит `envoy stop bot` и `envoy stop caila`, установит пакет и запустит `envoy up all --migrate`. На это время бот, Mini App и Caila будут недоступны. PostgreSQL, Redis и мониторинг продолжают работать при неизменных образах и конфигурации. Compose запускает недостающие сервисы и может пересоздать контейнеры при изменениях. При пересоздании Redis теряет данные в памяти. При временной ошибке обновления можно повторно запустить упавший job в GitHub Actions.
