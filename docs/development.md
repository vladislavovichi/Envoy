# Разработка

## Запуск из репозитория

Нужны Docker Engine с Compose v2 и Python 3.15. Скрипт создаёт `.env` со случайными ключами и паролем PostgreSQL.

```bash
python3 scripts/create_test_env.py
make up
make down
```

Все секреты (токены, ключи, `database_url`, `master_key`) хранятся только в `.env`. Файл исключён из git и из образов.

Генератор предназначен для локального запуска, сохраняет существующий `.env` и выбирает `fake`-транспорт. Для своей конфигурации заполните нужные поля из [`.env.example`](../.env.example). Для `ENVOY_AGENT_KEY` и `ENVOY_MASTER_KEY` укажите по 32 байта в hex. Для `postgres` нужен `ENVOY_DATABASE_URL`, для `aiogram` — `ENVOY_BOT_TOKEN`. В Compose имя хоста БД — `postgres`, локальный порт задаёт `ENVOY_POSTGRES_PORT`. PostgreSQL хранит данные в отдельном томе. Команда `make down` сохраняет этот том.

`make up` запускает PostgreSQL, применяет миграции и запускает приложение. `make migrate` применяет миграции отдельно. Образ `runtime` содержит рабочие зависимости и запускается без root.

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
