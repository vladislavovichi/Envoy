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

`make up` запускает PostgreSQL и Caila, применяет миграции и запускает приложение. Compose хранит журнал трафика в томе `caila-data`. Для выгрузки используйте `docker compose --project-directory . -f docker/compose.yaml exec -T caila envoy caila export`. Команда `make down` сохраняет журнал. `make migrate` применяет миграции отдельно. Образ `runtime` содержит рабочие зависимости и запускается без root.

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

После прохождения CI в [GitHub Releases](https://github.com/vladislavovichi/Envoy/releases) появятся wheel, исходный архив и файл `SHA256SUMS`. Проверенный Docker-образ публикуется в GHCR с тегом релиза и `latest`. `latest` указывает на наибольшую опубликованную стабильную версию `vX.Y.Z`.
