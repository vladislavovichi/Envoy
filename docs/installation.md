# Установка и обновление

## CLI из GitHub Releases

Команда ниже устанавливает или обновляет Envoy после публикации первого стабильного релиза. Нужны `uv`, `curl` и `jq`. `uv` использует Python 3.15 и создаёт отдельное окружение для CLI.

```bash
uv tool install --upgrade --python 3.15 "$(curl -fsSL https://api.github.com/repos/vladislavovichi/Envoy/releases/latest | jq -er '.assets[] | select(.name | test("^envoy-.*[.]whl$")) | .browser_download_url')"
```

Команда `envoy --help` показывает доступные подкоманды. Для запуска настройте переменные окружения или положите заполненный [пример конфигурации](../.env.example) под именем `.env` в рабочий каталог. С PostgreSQL примените миграции перед первым запуском и после обновления.

```bash
envoy migrate
envoy run
```

Mini App включён в пакет. Для его запуска укажите `ENVOY_MINIAPP_PORT` и `ENVOY_BOT_TOKEN`.

## Образ Docker

Образ Linux x86-64 можно скачать или обновить командой `docker pull ghcr.io/vladislavovichi/envoy:latest`. Для установки конкретной версии используйте тег образа, например `v0.1.0`. Для скачивания закрытого пакета сначала выполните `docker login ghcr.io`. Публичный доступ настраивается владельцем пакета в GHCR.

Для сборки из исходников и локальной проверки см. [разработку](development.md).
