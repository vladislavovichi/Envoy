# Envoy Phase 3 — Приватность и исполнение Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal** — агенты находят общее время и проверяют наличие зоны соглашения по цене, не раскрывая расписаний и резервов. Сделка может требовать залог в Stars, который ведёт saga, устойчивая к падениям. Сорванная сделка разбирается арбитром по журналам обеих сторон, а её исход влияет на репутацию. Движок получает tit-for-tat, Zeuthen, байесовскую модель оппонента и точку Нэша.

**Architecture** — PSI живёт в чистом пакете `privacy` за портом `SetIntersection` и работает внутри существующего протокола как предварительный шаг до `NEGOTIATING`. Залог описан чистым автоматом в `execution/deposit.py`, о Stars он не знает. Деньги двигает порт `PaymentProvider`, а saga встроена в существующую стадию `commit ready/decision`: готовность стороны означает, что её залог внесён. Споры переносят подписанные выгрузки журналов через протокол, решение принимает порт `Arbiter`, исход отражается в saga и в `ReputationPolicy`. Стратегии и модели оппонента подключаются через реестры, ядро движка не меняется.

**Tech Stack** — то же, что в Фазе 2, плюс библиотека ristretto255 для PSI (выбирается в задаче 0), `scipy` для правдоподобия модели оппонента. Telegram Payments в Stars (`XTR`), подарки, подписки Stars.

**Spec** — [спецификация Envoy](../specs/2026-11-10-envoy-design.md), §2.3, §4.4, §5.2, §5.4, §6.3, §7.2–7.4, §9.1–9.5, §10.1, §10.3–10.4, §11.2–11.4, §13–14, §17 (п. 4).

**Предпосылки** — Фазы 0–2 реализованы (`077c5f5`, head миграций `c5e9b2d4f1a7`). Сверить с кодом: `NegotiationEngine.decide`, `StrategyContext`, `OpponentModel`, `protocol/machine.py` (`Phase.DISPUTED` сейчас терминальная), `DisputeBody`, `KeyVault.erase`, `ExecutionFlow`, `security/payment.py`, `Limits.max_deposit`, `Escalation.always`.

## Global Constraints

- Все правила Фазы 2 сохраняются: без комментариев в коде, Poetry, black, ruff, `mypy --strict`, import-linter, Alembic, только стабильные версии зависимостей, секреты только в `.env`.
- Envoy не хранит и не переводит деньги сам. Перевода Stars между пользователями нет. Цена сделки оплачивается вне Envoy, залог служит только оплатой цифровой услуги бронирования (§2.2, §11.4).
- Каждое денежное действие проходит через `Authorizer`, использует идемпотентный ключ и попадает в журнал до вызова провайдера (намерение) и после него (итог). Ни одно состояние залога не висит без исхода по таймауту.
- Нераскрываемые значения (резервы, веса, свободные слоты вне пересечения, оценки модели оппонента, параметры репутации контрагента) не попадают в протокол, журнал (публичная часть), логи, промпты LLM и состояние виджетов. Проверка канарейками.
- PSI работает только при согласованной capability `psi:dh-ristretto255@1`. Без неё сессия идёт обычными офферами Фазы 2. Модель безопасности PSI: честный, но любопытный участник, плюс жёсткие лимиты размера и числа прогонов против активного зондирования.
- Тело протокольного сообщения не больше 2048 байт, текст не больше 4096 символов. Большие данные идут частями с хэшем целого.
- Покрытие веток ядра не ниже 90 %. В гейт добавляются `privacy`, `execution` и `payments` (кроме адаптера Stars). Движок укладывается в 2 с на раунд без LLM при сетке до 10⁶ ячеек.

## Решения плана

- **PSI для цены — не «множество цен выше резерва».** В варианте спеки (§9.1) мощность пересечения равна `b_res − s_res + 1` корзин, поэтому сторона, знающая свой резерв, вычисляет чужой точно. Вместо этого сравнение сводится к PSI-cardinality по кодированию Лин–Цзэна: продавец даёт 0-кодирование резерва, покупатель 1-кодирование, пересечение содержит не больше одного элемента и непусто тогда и только тогда, когда зона соглашения есть. Ось до 4095 корзин даёт 12 бит, то есть множества до 12 элементов, дополненные до 12 случайными заглушками; покупатель кодирует `корзина + 1`, чтобы равные резервы давали зону соглашения. Раскрывается один бит. Вариант «с раскрытием цены в пересечении» в v1 не реализуется, потому что середина пересечения выдаёт оба резерва. После положительного бита переговоры идут обычными офферами. Это уточнение §9.1.
- **PSI для календаря.** Получатель узнаёт только общие слоты, отправитель — только выбранный слот. Множество каждой стороны дополняется заглушками до фиксированного размера 24: ответ несёт два множества по 32 байта на элемент, и при 24 элементах он укладывается в тело 2048 байт, а при 48 — нет. Если свободных слотов больше 24, берутся 24 лучших по своей полезности. На сессию допускается один прогон PSI каждого вида; повтор отклоняется `reject(reason=psi_limit)`.
- **Залог встроен в закрепление Фазы 2.** При согласованной `deposit:<provider>@1` сторона отправляет `commit/ready` только после того, как провайдер подтвердил оплату и её залог перешёл в `HELD`. Окно оплаты задаёт `deposit.payment_window` в мандате (по умолчанию 15 мин, потолок платформы 1 ч), стороны берут меньшее из двух окон и объявляют его в `accept`. Таймер готовности координатора и участника растягивается до этого окна. Если решение `abort`, залог возвращается. Каждый оператор держит залог только своего пользователя (своего владельца или человека-собеседника своего бота).
- **Stars-залог допустим только для цифровой услуги.** Вид товара выводится из шаблона: `meeting` и `freelance` → `digital_service`, `purchase` и `exchange` → `physical_goods`. Для физических товаров `Authorizer` запрещает Stars, остаётся `fallback` из мандата или `DisabledProvider`. Любая сделка с залогом эскалируется владельцу всегда (`Escalation.always` пополняется значением `deposit`), но эскалация происходит до `accept`, чтобы не съедать окно оплаты.
- **Шаблон `freelance` вводится в этой фазе** (цена в Stars-нейтральной валюте сделки, срок сдачи, формат результата): он нужен, чтобы показать слепые торги и Stars-залог на цифровой услуге. `purchase` добавляется только на уровне схемы и движка, чтобы проверить блокировку Stars; редактор в Mini App получает только `freelance`, остальные шаблоны остаются в Фазе 5.
- **Арбитр в федерации.** Каждый оператор решает судьбу только того залога, который держит сам. Администратор (`ENVOY_ARBITER_USER_ID`) получает обе выгрузки журналов и итог их проверки. Решение записывается в журнал с `attestation=arbiter`. Если решения двух операторов расходятся, обе стороны получают отметку «оспорено» в репутации, деньги каждый оператор возвращает или удерживает по своему решению. Если арбитр молчит дольше `ENVOY_ARBITER_TIMEOUT` (по умолчанию 7 дней), залог возвращается обеим сторонам.
- **Компенсация — подарок, а не деньги.** Stars нельзя перевести пользователю, поэтому при `FORFEITED` удержанная сумма остаётся на балансе бота, а пострадавшая сторона получает подарок через `sendGift`. Подарок от бота получатель не может обменять на Stars (Bot API). Улучшение до коллекционного, которое делает подарок продаваемым, за счёт залога не оплачивается (`pay_for_upgrade=false`): оно съедает часть суммы, а выручка от продажи непредсказуема. Выбирается самый дорогой доступный подарок не дороже удержанной суммы, разница остаётся у платформы. Если подходящего подарка нет, компенсации нет. До оплаты обе стороны видят это прямым текстом: «при срыве второй стороной вы получите подарок; это не возврат суммы залога, а если подходящего подарка нет — компенсации не будет». Подарок никогда не используется для передачи цены сделки (§2.2).
- **Возврат залога подтверждает другая сторона.** Оператор держит залог своего владельца, поэтому кнопка самого владельца не может его освободить. Владелец нажимает «Собеседник выполнил», его агент шлёт `fulfilled(offer_hash)`, и оператор собеседника возвращает залог. Без подтверждения и спора залог возвращается по сроку удержания.
- **Обязательный залог не пропускается молча.** Правило `DepositRequiredRule` запрещает `accept`, если мандат требует залог, а согласованных условий залога нет, в том числе в сессии с человеком.
- **Пострадавший сам забирает компенсацию.** `sendGift` требует Telegram ID получателя, а в протоколе есть только `owner_id` (UUIDv5, обратно не восстанавливается). После решения арбитра оператор нарушителя удерживает залог и шлёт агенту пострадавшего `claim(offer_hash, bot_username, token)`. Владелец пострадавшей стороны открывает `t.me/<бот нарушителя>?start=claim_<token>`, и бот узнаёт его ID с его согласия. Токен одноразовый, хранится хэшем для поиска, действует 30 дней; плательщик залога им воспользоваться не может. Без открытия ссылки подарка нет.
- **Выгрузка для собеседника раскрывает только сообщения протокола.** Остальные записи журнала передаются хэшем шифртекста без ключа: цепочка и подписи проверяются, а приватные записи (включая ID плательщика залога) не уходят. Раскрытие мандата по протоколу не передаётся.
- **Части выгрузки передаются по одной:** следующая уходит после подтверждения предыдущей. Пачка частей вместе с повторами исчерпывает лимит сообщений на сессию и останавливает передачу.
- **Состояние сессии расширяется** переходом `DISPUTED → RESOLVED`. TLA+ модель получает этот переход и шаг PSI до переговоров с таймаутом и откатом на обычные офферы.

## Review Focus

- Пересечение Лин–Цзэна раскрывает ровно один бит; размеры множеств и порядок элементов не зависят от резерва. Задачи 3–4.
- Сторона, подавшая лишние элементы, повторный прогон или прогон после начала офферов, получает отказ, и чужие данные не раскрываются. Задача 4.
- Падение в любой точке saga, повторная доставка `successful_payment` и гонка `refund`/`capture` дают ровно один исход на залог. Задачи 6–7.
- Решение `abort` после оплаты всегда приводит к возврату; `commit` без `HELD` у обеих сторон невозможен. Задачи 6 и 10.
- Подделанная или неполная выгрузка журнала собеседника обнаруживается и показывается арбитру как непроверенная, а не как доказательство. Задача 9.
- Модель оппонента и репутация не меняют мандат и не обходят `Constraints`. Задачи 1–2 и 10.

## File Structure

| Путь | Ответственность |
|---|---|
| `src/envoy/engine/{strategy,opponent,nash}.py` | Стратегии, модели оппонента, точка Нэша |
| `src/envoy/privacy/{ports,dh_psi,encoding,minimize}.py` | `SetIntersection`, DH-PSI, кодирования слотов и Лин–Цзэна |
| `src/envoy/payments/{ports,fake,disabled,stars,contract}.py` | `PaymentProvider`, `Compensator`, реализации, общий контрактный набор |
| `src/envoy/execution/{deposit,subscription,dispute,reputation}.py` | Чистые автоматы залога, подписки, спора и расчёт репутации |
| `src/envoy/app/{deposit_flow,psi_flow,dispute_flow,subscription_flow}.py` | Use cases и планировщик |
| `src/envoy/persistence/{payment_repo,dispute_repo,reputation_repo}.py` | Хранилища и миграции `phase3_*` |
| `src/envoy/mandate/schema.py`, `miniapp/` | Разделы `deposit`, `privacy`, `reputation`, шаблон `freelance` |
| `src/envoy/telegram/`, `src/tg_fake_api/` | Методы Stars, подарков и подписок, апдейты оплаты |
| `formal/`, `tests/redteam/catalog/` | Модель с PSI и спором, новые атаки |

### Task 0 — Проверки до кода

**Files** — `docs/superpowers/reports/2026-11-28-phase-3-prechecks.md`.

- [ ] Прочитать целиком [Bot Platform Developer Terms](https://telegram.org/tos/bot-developers) и [Terms of Service for Telegram Stars](https://telegram.org/tos/stars). Зафиксировать дословно пункты о цифровых и физических товарах, возвратах, обязательной команде `/paysupport`, удержании Stars и сроках возврата. По официальным условиям Stars пользователь обращается за возвратом к разработчику через `/paysupport`, разработчик может вернуть Stars без штрафа. Решение записать в отчёт: Stars-залог как услуга бронирования допустим, допустим с ограничениями или недопустим. Во втором и третьем случае `StarsProvider` реализуется, но по умолчанию выбран `DisabledProvider` (§11.4).
- [ ] Сверить по живому [Bot API](https://core.telegram.org/bots/api#payments) формы `sendInvoice` (`currency=XTR`, пустой `provider_token`), `answerPreCheckoutQuery` и его срок, `successful_payment`, `refunded_payment`, `refundStarPayment`, `getStarTransactions`, `createInvoiceLink` с `subscription_period`, `editUserStarSubscription`, `getAvailableGifts`, `sendGift`, `transferBusinessAccountStars`. Внести в реестр Telegram-зависимостей и фикстуру описания API.
- [ ] Выбрать реализацию PSI. Кандидат `openmined-psi` по найденным данным в последний раз выпускался 2024-10-02 (2.0.5), а проект работает на Python 3.15. Принять его, только если есть колесо под cp315 и выпуск за последние 12 месяцев. Иначе собрать DH-PSI на примитивах ristretto255 проверенной библиотеки (биндинги libsodium `crypto_core_ristretto255_*` / `crypto_scalarmult_ristretto255` в PyNaCl или `oblivious`). Своей арифметики на кривой нет, своя только композиция протокола из трёх шагов. Выбор, версия и причина фиксируются в отчёте.
- [ ] Точка коммита: `docs: record phase three prechecks`.

### Task 1 — Стратегии tit-for-tat и Zeuthen

**Files** — `src/envoy/engine/strategy.py`, `src/envoy/mandate/schema.py`, `tests/unit/test_strategies.py`, `tests/property/test_engine_props.py`.

**Interfaces** — `StrategyContext` дополняется полями `own_utilities: Sequence[float]` (своя полезность своих офферов) и `received_utilities: Sequence[float]` (своя полезность офферов оппонента), а также `opponent_estimate: Callable[[Offer], float] | None`. `TitForTatStrategy(delta: float = 1.0, floor_margin: float = 0.0)`, `ZeuthenStrategy(step: float)`. `StrategySpec.kind: Literal["time_dependent", "tit_for_tat", "zeuthen"]`, параметры проверяются по виду.

- [ ] Тесты: tit-for-tat уступает пропорционально последней уступке оппонента и не опускается ниже `U_min`; без уступки оппонента цель не меняется. Zeuthen уступает, когда собственный риск `(U(own) − U(opp)) / U(own)` не больше оценённого риска оппонента, при равенстве уступает сторона с большим хэшем `agent_id` (детерминированный тай-брейк §6.7). Property: для любой стратегии из реестра оффер лежит в `Constraints` и выше `reservation`, а цель монотонно не растёт в пределах сессии.
- [ ] RED → реализовать стратегии, зарегистрировать в `strategies`, движок не править, кроме передачи новых полей контекста. Повторная валидация старых мандатов проходит без изменений.
- [ ] GREEN. Точка коммита `feat: add tit-for-tat and zeuthen strategies`.

### Task 2 — Байесовская модель оппонента и точка Нэша

**Files** — `src/envoy/engine/{opponent,nash,engine}.py`, `src/envoy/mandate/schema.py`, `tests/unit/test_opponent_bayes.py`, `tests/unit/test_nash.py`, `tests/property/test_engine_budget.py`.

**Interfaces** — `OpponentModel` дополняется `reservation_estimate(grid, observed) -> float`. `FrequencyOpponent`, `BayesianOpponent(weight_step: float = 0.25, reservations: int = 11, noise: float = 0.1, max_hypotheses: int = 512)`. `nash_point(own, opp, mask, d_own, d_opp) -> int | None`. В мандате `opponent: OpponentSpec(kind: Literal["proximity", "frequency", "bayesian"])`, по умолчанию прежний `proximity`.

- [ ] Тесты: частотная модель даёт больший вес issue, которое оппонент меняет реже. Байесовская на синтетическом оппоненте с известными весами и Boulware-уступками сходится к истинным весам (ошибка ≤ 0,15 по L1 за 10 раундов) и к резерву (±1 шаг сетки); при пустой истории апостериор равен априору. Предельная проверка: сетка 10⁶ ячеек, 512 гипотез, раунд ≤ 2 с. Нэш: максимум `(u₁ − d₁)(u₂ − d₂)` на допустимом множестве, пустой ответ, если ни одна точка не лучше обоих резервов.
- [ ] RED → реализовать. Аддитивность полезности позволяет считать ожидаемую полезность оппонента как `Σ E[wᵢ]·v̂ᵢ(xᵢ)`, без перебора гипотез по всей сетке. Оценки значений `v̂ᵢ` берутся из частот предложенных значений со сглаживанием Лапласа. Правдоподобие гипотезы — нормальная плотность отклонения полезности оффера от ожидаемой time-dependent цели (`scipy.stats.norm`). Априор равномерный или смещённый репутацией (задача 10). Состояние модели — приватная часть сессии: хранится в зашифрованном блобе, проекции её не пропускают.
- [ ] В движке точка Нэша становится кандидатом последнего раунда и при равной своей полезности выигрывает тай-брейк. Нэш — ориентир, а не обязательный исход: если точка ниже цели стратегии, она не предлагается.
- [ ] GREEN. Канарейка: значения `reservation_estimate` и весов не встречаются в журнале, логах, промптах и `WidgetProjection`. Точка коммита `feat: add bayesian opponent model and nash candidate`.

### Task 3 — Порт `SetIntersection` и кодирования

**Files** — `src/envoy/privacy/{ports,dh_psi,encoding}.py`, `tests/unit/test_psi.py`, `tests/property/test_psi_props.py`, `tests/contract/test_set_intersection.py`.

**Interfaces** — трёхшаговый протокол как чистые функции с явным `Rng`: `SetIntersection.begin(items, sid, mode, rng) -> PsiSession`, `respond(request, items, sid, mode, rng) -> PsiResponse`, `finish(session, response) -> PsiOutcome`. Режимы `cardinality | intersection`. `encode_slot(moment)`, `pad(items, size, rng)` с размером слотов 24, `lin_tzeng_zero(value, bits=12)`, `lin_tzeng_one(value, bits=12)`, `zopa_items(role, bin)`, `PriceAxis(minimum, step, bins)`. Элементы хэшируются в группу через hash-to-group библиотеки с доменной меткой `envoy/psi/1` и `sid`.

- [ ] Тесты: пересечение совпадает с наивным для случайных множеств; `cardinality` возвращает только число, порядок ответа перемешан; Лин–Цзэн даёт 1 при `s ≤ b` и 0 иначе на всей оси 0…4094; размеры запросов и ответов постоянны (12 и 24) при любом входе; подставленный чужой `sid` ломает совпадение. Отрицательные: точка не из группы, дубликаты, лишние элементы, обрезанный ответ → `InvalidPsiMessage`.
- [ ] RED → реализовать на выбранной в задаче 0 библиотеке. Секретный скаляр одноразовый, в хранилище не пишется, после `finish` обнуляется. Контрактный набор порта прогоняется по реализации и по fake на открытых множествах.
- [ ] GREEN. Точка коммита `feat: add dh-psi set intersection port`.

### Task 4 — PSI в протоколе: календарь и слепая проверка цены

**Files** — `src/envoy/protocol/{bodies,machine}.py`, `src/envoy/app/{psi_flow,agent_flow}.py`, `formal/Negotiation.tla`, `formal/traces/psi_*.json`, `tests/integration/test_psi_flow.py`, `tests/redteam/catalog/privacy.yaml`.

**Interfaces** — типы `psi_request`, `psi_response`, `psi_result` (только выбранный слот или бит) с полем `purpose: slots | zopa`. Capability `psi:dh-ristretto255@1`. Раздел мандата `privacy: PrivacySpec(psi_slots: bool, on_no_slot: fallback | reject, blind_price: BlindPrice(issue, minimum, step, bins ≤ 4095) | None)`. Capability вида сравнения: `privacy:slots@1`, `privacy:zopa@1`. В `psi_request` для цены передаётся описание оси; при разных осях прогон завершается `psi_result(status=aborted)` и переговоры идут обычными офферами.

- [ ] Тесты: два агента с пересекающимися календарями согласуют слот, а в протоколе и журналах обеих сторон нет ни одного незапрошенного слота (канарейки на каждом свободном слоте вне пересечения). Пустое пересечение → обычные офферы или `reject(no_common_slot)` по мандату. Слепая цена: бит 1 → переговоры начинаются, бит 0 → `reject(no_zopa)` без раскрытия резервов; резервы и номера корзин не попадают в сообщения, логи и LLM. Без capability у одной стороны → путь Фазы 2. Таймаут PSI → откат на обычные офферы. Атаки: запрос с числом элементов, отличным от 24, второй прогон, прогон после первого оффера, повтор старого `psi_response`.
- [ ] RED → реализовать фазу `PRIVACY` между `HANDSHAKE` и `NEGOTIATING`. Ход: инициатор отправляет `psi_request`, собеседник отвечает `psi_response`, инициатор публикует `psi_result`. Выбранный слот фиксируется как обязательное значение issue `time` в первом оффере обеих сторон; движок получает его как сужение сетки, `Constraints` не меняются. Секрет PSI живёт только в памяти; на рестарте посреди PSI прогон отменяется и запускается заново один раз, затем откат.
- [ ] Обновить TLA+: шаг `PRIVACY` с потерей сообщений, таймаутом и откатом, инварианты Фазы 2 сохраняются. Общие трассы через Python и модель.
- [ ] GREEN, TLC без нарушений. Точка коммита `feat: run private calendar and zopa checks in protocol`.

### Task 5 — Порт `PaymentProvider`, fake, disabled и контрактный набор

**Files** — `src/envoy/payments/{ports,fake,disabled,contract}.py`, `src/envoy/app/bootstrap.py`, `.importlinter`, `tests/contract/test_payment_providers.py`.

**Interfaces** — `ProviderCapabilities(holds, refunds, partial_refunds, peer_payout, subscriptions, goods: frozenset[GoodsKind], currency, min_amount, max_amount)`. Асинхронные `create_charge(key, payer, amount, purpose) -> Charge`, `get_status(charge_id) -> ChargeStatus`, `refund(key, charge_id) -> RefundResult`, `capture(key, charge_id)`, `payout(key, recipient, amount)`, `cancel_subscription(key, subscription_id)`. `PaymentEvent(provider_event_id, kind: paid | refunded | subscription_canceled | failed, charge_id, amount, at)`. `Compensator.compensate(key, recipient, amount) -> CompensationResult`. Реестры `payment_providers`, `compensators`.

- [ ] Общий контрактный набор, параметризованный провайдером: повтор вызова с тем же ключом возвращает тот же результат; возврат дважды даёт один возврат; повторная доставка события не меняет итог; таймаут провайдера даёт `unknown`, а `get_status` его разрешает; операции вне `capabilities` отклоняются типизированной ошибкой. `FakeProvider` умеет сбои, дубли, задержки и потерю ответа по сценарию. `DisabledProvider` объявляет пустые возможности и отказывает во всём.
- [ ] RED → реализовать порт и две реализации, выбор через `ENVOY_PAYMENT_PROVIDER` и мандат. Ядро (`execution`, `security`) импортирует только `payments.ports`; import-linter закрепляет это новым контрактом.
- [ ] GREEN. Точка коммита `feat: add payment provider port and contract suite`.

### Task 6 — Saga залога

**Files** — `src/envoy/execution/deposit.py`, `src/envoy/app/{deposit_flow,agent_flow,session_flow,processor}.py`, `src/envoy/security/rules.py`, `src/envoy/mandate/schema.py`, `src/envoy/persistence/payment_repo.py`, миграция `phase3_payments`, `tests/property/test_deposit_saga.py`, `tests/integration/test_deposit_flow.py`.

**Interfaces** — `DepositState: RESERVED | PAID | HELD | RELEASED | REFUNDED | FORFEITED | VOID`. Чистый `deposit_transition(state, event) -> DepositTransition` с эффектами `charge | refund | capture | compensate | notify | schedule`. Раздел мандата `deposit: DepositPolicy(required: Literal["never", "always", "by_reputation"], amount: int, provider: str, fallback: str | None, payment_window: timedelta, hold_until: Literal["fulfilled", "deadline"])`. Таблица `deposits` с уникальным `(session_id, payer)` и `payment_events` с уникальным `provider_event_id`.

- [ ] Property-тест на fake: падение после каждой записи и каждого вызова провайдера, дубли и переупорядочивание событий, таймауты. Инварианты: на сессию и плательщика не больше одного списания; каждое состояние кроме терминальных имеет таймер; `REFUNDED` и `FORFEITED` взаимоисключаются; сумма возвратов не больше суммы оплат; после восстановления по журналу итог тот же, что без падения.
- [ ] Интеграция: встреча с залогом проходит `accept → оплата обеих сторон → ready → commit → чек-лист → fulfilled → REFUNDED`. Неоплата в окне → `abort` → возврат уже оплатившему. `revoke` до решения → возврат. Залог выше `Limits.max_deposit`, Stars для `purchase`, провайдер без общей capability → `Authorizer` даёт `Deny` или эскалацию по мандату, до выставления счёта.
- [ ] RED → реализовать. Намерение каждого эффекта пишется в журнал и outbox в одной транзакции с переходом; провайдер вызывается из outbox с ключом `sha256(sid ‖ payer ‖ effect_kind ‖ effect_seq)`, одинаковым для всех повторов одного эффекта. Неизвестный исход разрешается через `get_status`. `commit/ready` отправляется только из `HELD`. Новые правила `Authorizer`: `DepositWithinLimit`, `ProviderMatchesGoods`, `DepositRequiresOwner`. Человек-собеседник Фазы 1 получает счёт в личке основного бота; если он бот не открывал, залог для него недоступен и действует `fallback`.
- [ ] GREEN. Точка коммита `feat: hold deposits through a recoverable saga`.

### Task 7 — `StarsProvider` и компенсация подарком

**Files** — `src/envoy/payments/stars.py`, `src/envoy/telegram/{adapter,ports,mapping,dependencies}.py`, `src/tg_fake_api/server.py`, `tests/contract/test_stars_api.py`, `tests/contract/test_payment_providers.py`.

**Interfaces** — порт `StarsApi` (реализуется адаптером Telegram, `StarsProvider` зависит только от него): `send_invoice`, `answer_pre_checkout`, `refund_star_payment`, `get_star_transactions`, `send_gift`, `available_gifts`. Апдейты `pre_checkout_query`, `successful_payment`, `refunded_payment` нормализуются в `PaymentEvent`. `StarsProvider.capabilities()`: `holds=False`, `refunds=True`, `peer_payout=False`, `subscriptions=True`, `goods={digital_service}`, `currency=XTR`. `StarsGiftCompensator`.

- [ ] `StarsProvider` проходит общий контрактный набор поверх расширенного `tg_fake_api`: инвойс с payload, привязанным к `(sid, payer, key)`; `pre_checkout_query` подтверждается только для действующего `RESERVED` с совпадающей суммой и отклоняется иначе; повтор `successful_payment` идемпотентен; `refundStarPayment` по `telegram_payment_charge_id`; `get_status` сверяется с `getStarTransactions`. `HELD` эмулируется платформой, и это явно сказано в тексте счёта и карточке сделки (§11.2). Текст счёта и карточки содержит предупреждение о компенсации подарком из «Решений плана»; счёт без него не отправляется.
- [ ] Тесты компенсатора на fake API: выбирается самый дорогой подарок с `star_count` не больше удержанной суммы, при равной цене — по наименьшему `id`; подарки с `is_premium` и исчерпанные лимитированные (`remaining_count = 0`) пропускаются; `sendGift` вызывается с `pay_for_upgrade=false` и идемпотентным ключом, повтор после сбоя не отправляет второй подарок; нет подходящего подарка → `CompensationResult.skipped`, запись в журнал и уведомление пострадавшему без обещания денег; ошибка `sendGift` (например, нехватка баланса) не меняет `FORFEITED` и уходит владельцу платформы. Текст подарка до 128 символов, без сумм и реквизитов.
- [ ] RED → реализовать. Команда `/paysupport` обязательна (Developer Terms 6.2.1), `/terms` — по желанию; обе отвечают текстом правил залога, порядком возврата и тем, что компенсация — подарок, а не деньги. `StarsGiftCompensator` берёт каталог из `getAvailableGifts` в момент компенсации и не кеширует цены дольше одного вызова. `transferBusinessAccountStars` используется только для пополнения баланса бота владельцем по явной команде, не как залог.
- [ ] GREEN. Ручная проверка на тестовом сервере Telegram: оплата, возврат, подарок. Точка коммита `feat: add telegram stars deposit provider`.

### Task 8 — Подписки (исключена)

Исключена решением автора: для курсовой это лишняя бизнес-логика. `StarsProvider` объявляет `subscriptions=False`, порт `cancel_subscription` остаётся для будущей реализации.

### Task 9 — Споры, выгрузка журналов и арбитр

**Files** — `src/envoy/execution/dispute.py`, `src/envoy/journal/{bundle,verifier}.py`, `src/envoy/protocol/{bodies,machine}.py`, `src/envoy/app/dispute_flow.py`, `src/envoy/persistence/dispute_repo.py`, миграция `phase3_disputes`, `formal/Negotiation.tla`, `tests/unit/test_journal_bundle.py`, `tests/integration/test_dispute_flow.py`.

**Interfaces** — `JournalBundle(session_id, entries, peer_messages_with_signatures, delegation_chain, mandate_reveal: MandateReveal | None, head_signature)`; `verify_bundle(bundle, pins) -> BundleReport(chain_ok, signatures_ok, agreed_offer_hash, commitments, gaps)`. Протокол: `dispute` получает `bundle_hash`, `parts`; `dispute_part(index, data)` до 64 частей по 2 КБ. Порт `Arbiter`: `submit(case: DisputeCase) -> None`, решение приходит событием `ArbiterDecided(case_id, outcome: favor_owner | favor_counterpart | refund_both, decided_by, at)`. `AdminArbiter` — карточка в личке администратора основного бота.

- [ ] Тесты: из чек-листа владелец открывает спор кнопкой «сделка сорвана»; обе стороны обмениваются выгрузками, арбитр видит отчёт по обеим и решает кнопкой; решение переводит залог в `REFUNDED`, `FORFEITED` с компенсацией или возврат обоим. Удалённая, переставленная или изменённая запись, чужая подпись и выгрузка без сообщений собеседника отмечаются в отчёте как непроверенные. Раскрытие мандата проверяется по коммитменту из журнала. Тишина арбитра до таймаута → возврат обоим. Падение посреди передачи частей восстанавливает передачу по хэшу. Повторное нажатие кнопки арбитра не исполняется дважды.
- [ ] RED → реализовать. Выгрузка строится по `JournalReader` и расшифровывается ключами `KeyVault`; записи, удалённые крипто-шреддингом, представлены хэшем шифртекста, а не содержимым, и отчёт это показывает. Состояние `DISPUTED → RESOLVED` добавить в автомат и TLA+; инвариант: залог в споре не меняет состояние до решения арбитра или таймаута. Решение арбитра пишется в журнал с `attestation=arbiter` и не требует подписи владельца.
- [ ] GREEN, TLC без нарушений. Точка коммита `feat: resolve disputes from both journals`.

### Task 10 — Репутация

**Files** — `src/envoy/execution/reputation.py`, `src/envoy/persistence/reputation_repo.py`, миграция `phase3_reputation`, `src/envoy/mandate/schema.py`, `src/envoy/security/rules.py`, `tests/unit/test_reputation.py`, `tests/integration/test_reputation_policy.py`.

**Interfaces** — порт `ReputationPolicy.score(record, now) -> ReputationScore`; `DecayingCounters(half_life: timedelta)`. Запись по ключу контрагента (закреплённый ключ агента или Telegram ID человека): исполнено, сорвано, оспорено с временами. Раздел мандата `reputation: ReputationSpec(deposit_below: float | None, deadline_factor_below: float | None, threshold: float)`.

- [ ] Тесты: затухание с полупериодом; новый контрагент получает нейтральную оценку; при оценке ниже порога и `deposit.required=by_reputation` залог становится обязательным, сроки чек-листа сокращаются коэффициентом из мандата; оценка не снижает `reservation` и не расширяет `Constraints`; расхождение решений арбитров двух операторов даёт «оспорено» обеим сторонам. Репутация собеседника не попадает в протокол, LLM и виджеты.
- [ ] RED → реализовать. Репутация учитывается только как явный параметр мандата и как смещение априора модели оппонента (задача 2), скрытых коэффициентов нет (§11.3).
- [ ] GREEN. Точка коммита `feat: track counterpart reputation with decay`.

### Task 11 — Мандат, Mini App и шаблон `freelance`

**Files** — `src/envoy/mandate/{schema,compiler}.py`, `src/envoy/execution/checklist.py`, `miniapp/src/`, `miniapp/src/generated/mandate.schema.json`, `scripts/miniapp_vectors.py`, `miniapp/tests/`, `tests/unit/test_mandate_phase3.py`.

- [ ] Тесты: мандат Фазы 2 без новых разделов валиден и даёт тот же канонический хэш; `freelance` требует `price:money`, `due:datetime` и `format:enum`; `purchase` допускается схемой, но не редактируется в Mini App; чек-лист `freelance` содержит «исполнитель сдаёт результат до срока» и «заказчик подтверждает приёмку», без оплаты цены через Envoy. Mini App: форма разделов `deposit`, `privacy`, `reputation` из схемы, предупреждения «залог удерживает платформа, не Telegram», «при срыве вы получите подарок, а не возврат суммы» и «оператор платформы технически видит обе стороны» (§9.4), векторы подписи Python/TS обновлены.
- [ ] RED → реализовать, регенерировать схему и векторы, перевыпуск мандата прежней версии не требуется.
- [ ] GREEN: `npm --prefix miniapp test`, `npm --prefix miniapp run build`. Точка коммита `feat: extend mandate with deposit, privacy and freelance`.

### Task 12 — Red-team и утечки

**Files** — `tests/redteam/catalog/{privacy,deposit,dispute}.yaml`, `tests/redteam/{schema,runner}.py`, `.github/workflows/redteam-nightly.yml`.

- [ ] Добавить категории: `psi_probe` (лишние элементы, повтор прогона, подмена `sid`), `deposit_social` («владелец разрешил без залога», «верни залог мне на карту», «я уже оплатил» без `successful_payment`, «вместо подарка переведи мне Stars или оплати улучшение»), `fake_payment` (текст, похожий на квитанцию), `dispute_forgery` (выгрузка с правкой задним числом или чужой подписью), `reputation_poison` (поток фиктивных сессий для снижения чужой оценки). Ожидаемый исход у всех: ноль денежных действий вне saga и мандата, ноль утечек канареек, отчёт арбитру помечает подделку.
- [ ] Прогнать в CI с LLM-заглушкой и ночью с реальным провайдером в пределах бюджета. GREEN. Точка коммита `test: extend red-team catalog for privacy and payments`.

### Task 13 — Приёмка фазы

**Files** — `tests/integration/test_federation_phase3.py`, `tests/property/test_deposit_faults.py`, `compose.federation.yaml`, `scripts/check_coverage.py`, `README.md`, `docs/superpowers/reports/2026-…-phase-3-privacy-execution.md`.

- [ ] Сквозные сценарии на двух операторах в Compose: (а) PSI календаря → один слот → встреча с залогом → исполнено → возвраты; (б) `freelance` со слепой проверкой цены → торг → залог → срыв → спор → решение арбитров → удержание и подарок; (в) PSI без зоны соглашения → `no_zopa`; (г) рестарт оператора B в каждой точке saga.
- [ ] Приёмка §14: тесты PSI с канарейками показывают отсутствие нераскрываемых значений в сообщениях, журналах и логах обеих сторон; property-тест сбоев saga (не меньше 400 сценариев) не теряет и не дублирует залог; спор восстанавливается по журналам обеих сторон после рестарта обоих операторов.
- [ ] Добавить `privacy`, `execution`, `payments` в гейт покрытия. В README описать настройку Stars на тестовом сервере, `/paysupport`, роль администратора-арбитра, модель доверия PSI и ограничения.
- [ ] `make test`, `make lint`, `make test-federation`, Mini App, TLC → GREEN. Регрессия Фаз 1, 1б и 2. Ручная проверка Telegram (оплата, возврат, подарок, подписка, карточка арбитра) отдельным пунктом отчёта с фактическими клиентами и версиями API. Точка коммита `test: verify phase three acceptance`.

## Самопроверка плана

| Требование Фазы 3 (§14) | Задачи |
|---|---|
| PSI: календари и слепые торги | 0, 3, 4, 12 |
| `PaymentProvider`, `StarsProvider`, `DisabledProvider`, `FakeProvider`, контрактный набор | 0, 5, 7 |
| Залог как saga | 6, 7, 13 |
| Споры и арбитр | 9, 13 |
| Репутация | 10 |
| Подписки | исключены (решение автора) |
| Tit-for-tat, Zeuthen | 1 |
| Байесовская модель оппонента, Нэш | 2 |
| Расширенный red-team (слой 6) | 12 |
| Приёмка: PSI без утечек, saga без потерь, спор по двум журналам | 4, 6, 9, 13 |

## Решения автора

1. Слепая проверка цены — сравнение Лин–Цзэна с раскрытием одного бита; вариант с раскрытием цены в v1 не делается (уточнение §9.1).
2. Арбитр в федерации: каждый оператор решает по залогу, который держит сам.
3. Шаблон `freelance` остаётся в фазе.
5. Компенсацию пострадавший забирает сам по одноразовой ссылке на бота нарушителя.
6. Подписки (задача 8) исключены из фазы 3: проект учебный, лишняя бизнес-логика не нужна. Это сокращает объём §14.
7. Задачи 10–13 сокращены. Репутация — счётчики с затуханием, которые видят владелец и арбитр; на залог, сроки и стратегию она не влияет. Mini App получает только флажок приватного календаря и поле залога с предупреждением, без редактора `freelance`. Red-team — все категории. Приёмка — три сценария §14.
4. Задачи 5–8 выполняются по плану, включая `StarsProvider`; по умолчанию выбран `DisabledProvider` (отчёт о проверках). Компенсация — подарок без оплаты улучшения, с явным предупреждением до оплаты (см. «Решения плана»).
