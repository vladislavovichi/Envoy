# Статус реализации

Envoy разрабатывается как курсовой проект по дисциплине «Технологии программирования» в ГУАП. Для установки используйте [последний стабильный релиз](https://github.com/vladislavovichi/Envoy/releases/latest). Таблица ниже описывает сценарии и проверки в текущей ветке репозитория.

## Готовность сценариев

| Сценарий | Что доступно в репозитории | Проверки |
| --- | --- | --- |
| Встреча в Telegram Business | Переговоры, запрос решения владельца, встречи и напоминания | [Сквозные тесты с fake Bot API](../tests/integration/test_meeting_e2e.py) |
| Личный кабинет | Редактор условий, расписание, тестовая подписка, Яндекс Календарь, роли и настройки | [Тесты Mini App](../miniapp/tests) и [интеграционные тесты](../tests/integration) |
| Представление для владельца | Текстовые карточки и виджеты, эскалация, ежедневная сводка | [Отчёт](superpowers/reports/2026-11-27-phase-1b-owner-widgets.md) и [ручной чек-лист](superpowers/reports/2026-11-21-phase-1b-widget-checklist.md) |
| Общая встреча через одного бота | Два аккаунта Telegram Business подключают один бот Envoy. Он согласует встречу по опубликованным условиям обоих участников | [Сквозные тесты общей встречи](../tests/integration/test_meeting_e2e.py) |
| Отдельный бот у каждого участника | Сценарий отложен. В репозитории есть подписанный протокол и делегирования | [Тест двух независимых операторов](../tests/integration/test_federation_meeting.py) и [модель TLA+](../formal/Negotiation.tla) |
| Приватность и исполнение | Сравнение слотов и цен, залог, споры и репутация на стенде с отдельными ботами | [Приёмочные тесты](../tests/integration/test_phase3_acceptance.py) и [отчёт фазы](superpowers/reports/2026-11-28-phase-3-privacy-execution.md) |

Ссылки на тесты показывают, какие сценарии можно воспроизвести без реального Telegram. В отчётах фаз 1–3 ручные прогоны в Telegram перечислены как открытые. Для полного подтверждения нужны реальные Business-подключения, клиенты с Mini App, отдельные боты для федерации и проверка платежей Stars. Многосторонние сделки, каналы и голосовой мандат отложены.

## Проектные материалы

В [исходной спецификации](superpowers/specs/2026-11-10-envoy-design.md) зафиксированы цели и проектные решения. Планы и отчёты отражают состояние проекта на даты публикации.

| Этап | План | Отчёт |
| --- | --- | --- |
| 0. Фундамент | [План](superpowers/plans/2026-11-10-phase-0-foundation.md) | [Отчёт](superpowers/reports/2026-11-16-phase-0-foundation.md) |
| 1. Встреча с человеком | [План](superpowers/plans/2026-11-10-phase-1-meeting-with-human.md) | [Отчёт](superpowers/reports/2026-11-24-phase-1-meeting-with-human.md) |
| 1б. Виджеты владельца | [План](superpowers/plans/2026-11-21-phase-1b-owner-widgets.md) | [Отчёт](superpowers/reports/2026-11-27-phase-1b-owner-widgets.md) |
| 2. Агент ↔ агент | [План](superpowers/plans/2026-11-21-phase-2-agent-to-agent.md) | [Отчёт](superpowers/reports/2026-11-28-phase-2-agent-to-agent.md) |
| 3. Приватность и исполнение | [План](superpowers/plans/2026-11-28-phase-3-privacy-execution.md) | [Предварительные проверки](superpowers/reports/2026-11-28-phase-3-prechecks.md), [отчёт](superpowers/reports/2026-11-28-phase-3-privacy-execution.md) |
| Grafana и Mini App на VPS | [План](superpowers/plans/2026-12-12-grafana-vps-miniapp.md) | [Текущее руководство](operations.md#grafana-при-установке-cli) |
