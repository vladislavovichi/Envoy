# Grafana на VPS и переход из Telegram Mini App

**Цель** — администратор Envoy открывает дашборд из вкладки «Метрики» и входит в Grafana под своей учётной записью.

**Схема** — `Telegram Mini App → https://grafana.example.org → Caddy → Grafana → Prometheus`. Loki можно подключить отдельно для просмотра журналов. Grafana работает в своём контейнере на том же Linux VPS, где запущен Envoy. Имя `grafana.example.org` в примерах заменяется реальным именем.

## 1. Выбрать схему сети по текущему запуску Envoy

- [ ] На VPS выяснить, запущен ли Envoy через Compose или через CLI, где работает Caddy и свободен ли локальный порт `3000`. Сохранить текущий Caddyfile и активный TOML перед изменениями. Дальнейшие шаги предполагают, что Caddy работает на хосте.
- [ ] **Envoy в Compose.** Добавить сервис `grafana` в `docker/compose.yaml` или в отдельный overlay того же Compose-проекта. Подключить Grafana к сети сервисов `prometheus` и `loki`. Опубликовать `127.0.0.1:3000:3000` для Caddy. Адреса источников данных — `http://prometheus:9090` и, при необходимости, `http://loki:3100`. Использовать тот же Compose project name и набор файлов, что у действующего стека. [Сети Docker Compose](https://docs.docker.com/compose/how-tos/networking/)
- [ ] **Envoy установлен через CLI.** Настроить в активном `envoy.toml` `metrics_host = "127.0.0.1"`, `metrics_port = 9108` и `caila_metrics_port = 9109`. Применить настройки командами `envoy restart caila` и `envoy restart bot` из каталога установки. Проверить оба `/metrics` локально. Запустить Prometheus отдельно, если его ещё нет. Он должен собирать `127.0.0.1:9108` и `127.0.0.1:9109` и слушать `127.0.0.1:9090`. Для такого размещения на Linux можно запустить контейнеры Grafana и Prometheus с `network_mode: host`, без `ports`. В Grafana задать `GF_SERVER_HTTP_ADDR=127.0.0.1`, а в Prometheus `--web.listen-address=127.0.0.1:9090`. Тогда источники доступны по `http://127.0.0.1:9090` и `http://127.0.0.1:3100` (Loki, если запущен сборщик CLI). [Мониторинг Envoy](../../telegram.md#логи-в-grafana) · [Сетевые режимы Docker](https://docs.docker.com/compose/how-tos/networking/#change-the-network-mode)

## 2. Запустить Grafana и проверить данные локально

- [ ] Взять официальный Docker-образ Grafana с закреплённым актуальным стабильным тегом. Подключить именованный том к `/var/lib/grafana`, задать `restart: unless-stopped` и `GF_SERVER_ROOT_URL=https://grafana.example.org/`. Установить уникальный пароль администратора через защищённый файл `GF_SECURITY_ADMIN_PASSWORD__FILE` при первом запуске. Явно выключить анонимный доступ и самостоятельную регистрацию через `GF_AUTH_ANONYMOUS_ENABLED=false` и `GF_USERS_ALLOW_SIGN_UP=false`. [Grafana в Docker](https://grafana.com/docs/grafana/latest/setup-grafana/installation/docker/) · [Настройки Grafana](https://grafana.com/docs/grafana/latest/setup-grafana/configure-grafana/)
- [ ] Проверить конфигурацию командой `docker compose config --quiet` с фактическими флагами запуска. Запустить Grafana и проверить с VPS `curl -fsS http://127.0.0.1:3000/api/health`. Открыть интерфейс через SSH-туннель для начальной настройки или выполнить настройку после включения HTTPS из следующего раздела.
- [ ] Добавить Prometheus как источник данных и выполнить запрос `up{job=~"envoy|envoy-caila"}`. Для CLI задать те же имена заданий при настройке сбора. Ожидаются две серии со значением `1`. Создать дашборд `Envoy` с этими показателями и счётчиком `envoy_operations_total` после тестового действия в Mini App. Если нужны журналы, подключить Loki и отдельно проверить права доступа. Журналы могут содержать переписку и ответы модели. [Конфигурация сбора в Envoy](../../../docker/prometheus.yml) · [Содержимое журналов](../../telegram.md#логи-в-grafana)

## 3. Опубликовать HTTPS и ограничить доступ

- [ ] Направить DNS-запись `A` на публичный IPv4 VPS. Добавить `AAAA` при рабочем IPv6. Оставить Caddy входящие TCP `80` и `443` для веб-доступа и сертификата. Добавить отдельный блок к действующей конфигурации, проверить её через `caddy validate` и перезагрузить Caddy. [Caddy и автоматический HTTPS](https://caddyserver.com/docs/automatic-https)

```caddyfile
grafana.example.org {
    reverse_proxy 127.0.0.1:3000
}
```

- [ ] С устройства вне сети VPS открыть `https://grafana.example.org/`. Проверить доверенный сертификат и форму входа в приватном окне. Убедиться, что прямые подключения к портам `3000`, `9090`, `3100`, `9108` и `9109` на публичном IP недоступны.
- [ ] Создать отдельную учётную запись Grafana с ролью Viewer для просмотра. При подключении Loki проверить, кому разрешены запросы к этому источнику. Обычная роль Viewer в OSS может выполнять запросы к источникам данных организации. Для аудитории без доступа к журналам оставить Loki в отдельной организации или подключить его позже. [Роли Grafana](https://grafana.com/docs/grafana/latest/administration/roles-and-permissions/)

## 4. Привязать существующую кнопку Mini App

- [ ] После создания дашборда скопировать его обычную HTTPS-ссылку из Grafana. Записать её в активный `envoy.toml` при CLI-установке или в `docker/envoy.toml` в Compose. Ссылка ниже показывает формат с UID и названием дашборда.

```toml
grafana_url = "https://grafana.example.org/d/UID/envoy"
```

- [ ] Применить изменение. Для CLI выполнить `envoy restart miniapp` из каталога установки. Для Compose пересоздать `app` через `docker compose … up -d --no-deps --force-recreate app` с теми же `--project-directory`, `-f` и именем проекта, что у рабочего стека. Ссылку читает бэкенд, а Mini App уже показывает её во вкладке «Метрики». [Документация Envoy](../../telegram.md#логи-в-grafana) · [Код кнопки](../../../miniapp/src/admin.ts#L46)
- [ ] Проверить в мобильном и настольном Telegram под админом. Путь — `/menu` → «Настройки» → «Админ-панель» → «Метрики» → «Открыть Grafana». После входа открывается нужный дашборд. У обычного пользователя вкладка скрыта. Прямой доступ к дашборду в приватном окне требует входа в Grafana. [Проверки прав в Envoy](../../../tests/integration/test_admin_panel.py)
- [ ] Если переход ломается на одном из клиентов Telegram, изменить обработчик существующей ссылки в `miniapp/src/admin.ts` и добавить опциональный `openLink` в `miniapp/src/telegram.ts`. Вызывать `Telegram.WebApp.openLink(url)` прямо по клику при наличии метода, сохраняя обычную ссылку для браузера. Проверить `npm --prefix miniapp run build` и повторить проверку на клиентах, где возникла проблема. [Telegram Mini Apps API](https://core.telegram.org/bots/webapps#initializing-mini-apps)

## Откат

Убрать `grafana_url` из активного TOML и повторить применение настроек Envoy, чтобы скрыть кнопку. Для снятия публикации удалить блок Grafana из активного Caddyfile, проверить и перезагрузить Caddy. Остановить только контейнер Grafana и сохранить её том для восстановления.
