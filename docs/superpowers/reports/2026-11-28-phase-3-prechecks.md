# Фаза 3: проверки до кода — 2026-11-28

## Правила Telegram для Stars

Прочитаны [Bot Platform Developer Terms](https://telegram.org/tos/bot-developers) (дословно разделы 1–7.4, примерно 40 000 из 55 685 знаков; разделы 7.5–14 получены только пересказом) и [Terms of Service for Telegram Stars](https://telegram.org/tos/stars) (полностью). Страницы читал субагент, цитаты короткие.

| Тема | Что сказано |
|---|---|
| Физические товары (6.1) | "Telegram does not process payments for physical goods and services." |
| Цифровые товары (6.2) | Только Stars ("must be executed exclusively through the exchange of Telegram Stars"), сторонние провайдеры запрещены |
| Возвраты (6.2.1, Stars 3.1) | Разработчик возвращает Stars полностью через метод Bot API, без штрафа. Фиксированного срока нет |
| `/paysupport` | Обязателен для любого приложения. `/terms` в прочитанных частях не упоминается |
| Удержание Telegram (6.2.4) | Telegram может временно удержать или списать Stars с баланса бота. Stars могут быть недоступны для вывода до 21 дня |
| Хранение денег (6.2.2) | "Telegram is not a financial institution and does not act as a custodian of your funds" |
| Эскроу, залоги, перевод между пользователями, штрафные удержания | Пунктов не найдено |

**Решение: Stars-залог за услугу бронирования допустим с ограничениями.** Прямого запрета не найдено, прямого разрешения тоже. Telegram не выступает хранителем средств, поэтому удержание существует только как обязательство платформы Envoy, а удержание штрафа нигде не описано. Разделы 7.5–14 дословно не прочитаны. По правилу плана `StarsProvider` реализуется, но по умолчанию выбран `DisabledProvider`; Stars включаются явной настройкой `ENVOY_PAYMENT_PROVIDER=stars` после того, как оператор сам прочитал условия.

Следствие для спеки §11.2: `FiatTelegramPaymentsProvider` не годится для цифровых услуг (6.2), только для физических товаров.

## Bot API

Прочитана [страница справочника](https://core.telegram.org/bots/api), в шапке — Bot API **10.5** (22.11.2026), новее версии 10.4 из спеки.

| Метод или объект | Что важно для кода |
|---|---|
| `sendInvoice`, `createInvoiceLink` | `currency=XTR`, пустой `provider_token`, ровно один `LabeledPrice`, `payload` 1–128 байт, `title` 1–32, `description` 1–255 |
| `answerPreCheckoutQuery` | Ответ за **10 секунд**; при `ok=False` нужен `error_message` |
| `successful_payment` | `telegram_payment_charge_id`, `invoice_payload`, `total_amount`; для подписок `subscription_expiration_date`, `is_recurring`, `is_first_recurring` |
| `refunded_payment` | `invoice_payload`, `telegram_payment_charge_id`, `total_amount` |
| `refundStarPayment` | `user_id`, `telegram_payment_charge_id` |
| `getStarTransactions` | `offset`, `limit` 1–100; `id` входящей оплаты равен `telegram_payment_charge_id`, у возврата тот же `id` |
| Подписки | `subscription_period` только **2 592 000 с (30 дней)**, цена не выше **10 000** Stars |
| `editUserStarSubscription` | `user_id`, `telegram_payment_charge_id`, `is_canceled` |
| `getAvailableGifts`, `sendGift` | Подарок оплачивается с баланса бота, `Gift.star_count` — цена; получатель не может конвертировать подарок в Stars (по описанию `sendGift`) |
| `transferBusinessAccountStars` | 1–10 000 Stars, право `can_transfer_stars` |

Расхождение со спекой §11.2: там сказано, что получатель компенсации может конвертировать подарок в Stars. Справочник говорит обратное. Карточка компенсации не должна обещать конвертацию.

## Библиотека PSI

| Кандидат | Состояние на PyPI | Итог |
|---|---|---|
| `openmined-psi` | 2.0.6, 2025-06-24; колеса под cp315 и sdist не найдены; выпуску больше 12 месяцев | Отклонён |
| `PyNaCl` | 1.6.2; привязок ristretto255 нет | Отклонён |
| `oblivious` | 7.0.0, 2023-04 | Отклонён: давно не выпускался |
| `rbcl` | 1.1.2, 2025-12-05; колёса abi3 для Linux, macOS, Windows; на Python 3.15.2 импортируется, есть `crypto_core_ristretto255_from_hash`, `crypto_scalarmult_ristretto255`, `is_valid_point`, `scalar_random` | **Выбран** |

`rbcl` — привязки libsodium. Своей арифметики на кривой в проекте нет, своя только композиция трёх шагов DH-PSI. `scipy` 1.18.1 имеет колёса cp315 и добавлен для модели оппонента.

## Базовое состояние

Ветка `feat/phase-3-privacy-execution` от `cc1a61f`. До изменений кода: 756 passed (хост Windows, PostgreSQL через testcontainers), `mypy --strict` и `lint-imports` без замечаний.
