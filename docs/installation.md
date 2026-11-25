# Установка и обновление

## CLI из GitHub Releases

Команда устанавливает или обновляет Envoy до последнего стабильного релиза. Нужны `uv`, `curl` и `jq`. `uv` использует Python 3.15 и создаёт отдельное окружение для CLI.

```bash
curl -fsSL https://raw.githubusercontent.com/vladislavovichi/Envoy/main/scripts/install.sh | bash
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
