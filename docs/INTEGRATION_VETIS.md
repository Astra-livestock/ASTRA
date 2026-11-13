# Интеграция с ВетИС.API (Хорриот / Цербер)

Практическое руководство по развёртыванию и эксплуатации модуля
`apps.integration`. Состоит из трёх частей:

1. **Архитектурный обзор** — компоненты, поток данных, протокол AMS.
2. **Onboarding** — что сделать, чтобы включить боевую интеграцию у заказчика.
3. **Эксплуатация** — мониторинг, диагностика, восстановление.

Место интеграции в общей архитектуре — [ARCHITECTURE.md, «Интеграция с ВетИС»](ARCHITECTURE.md#интеграция-с-ветис).

---

## 1. Архитектурный обзор

### 1.1. Слои

```
 событие учёта (взвешивание, перемещение, выбраковка, вет. действие, идентификатор)
        │  та же транзакция БД
        ▼
 signals.py → mappers (pydantic: строгий контракт) → services.create_outbox_event()
        │
        ▼
 OutboxEvent (PENDING) ──────────────────────────────────────────────┐
        │ celery-beat, раз в минуту                                  │
        ▼                                                            ▼
 tasks.outbox_retry  (submit-фаза)                  tasks.outbox_poll_results (poll-фаза)
        │  аренда события условным UPDATE, HTTP — вне транзакции     │
        ▼                                                            ▼
                         VetisOutboxProcessor
                                 │  OperationSpec (операции AMS.HRT.*)
                                 ▼
             transport.VetisClient
              ├─ MockVetisClient   (VETIS_ENV=mock — встроенный симулятор)
              └─ SoapVetisClient   (VETIS_ENV=t2 / prod — SOAP 1.1 + WS-Security)
```

Протокол — двухфазный **AMS** (Application Management Service):

1. `submitApplicationRequest` — заявка с `localTransactionId`, ответ — `applicationId`;
2. `receiveApplicationResultRequest` — опрос результата по `applicationId`,
   пока статус не станет `COMPLETED` или `REJECTED`. ВетИС хранит результат 3 дня.

Тело заявки собирается вручную (`lxml`), подписывается WS-Security
UsernameToken (PasswordDigest), GUID связанных сущностей берутся только из
`VetisEntityRef` (без локальных UUID).

Дополнительные потоки:

- **Сверка** (`tasks.reconcile_vetis_changes`, ежечасно в :20) запрашивает
  `GetXxxChangesList`, обновляет `VetisEntityRef` и создаёт
  `ReconciliationConflict`, если запись изменена в ВетИС извне.
- **Справочники** (`tasks.refresh_vetis_dictionaries`, ежедневно в 03:15)
  заполняют `VetisDictionaryEntry` (в mock — фиксированный набор).
- **Уведомления** (`tasks.dead_letter_notify`, ежечасно) — администраторам о
  событиях в DEAD_LETTER / REJECTED / EXPIRED / MANUAL.

### 1.2. Состояния OutboxEvent

```
 PENDING ──submit OK──▶ AWAITING_RESULT ──poll COMPLETED──▶ SENT
    │  ▲                   ├─ ACCEPTED / IN_PROCESS → повторный poll
    │  │                   ├─ poll REJECTED ─────────────▶ REJECTED
    │  │                   ├─ TTL 3 дня истёк ───────────▶ EXPIRED
    │  │                   └─ ответ не удалось сохранить ▶ MANUAL
    │  └── «Повторить» (оператор)
    ├─ временная ошибка ─▶ FAILED ─(повтор по графику)─▶ … ─ 8-я неудача ─▶ DEAD_LETTER
    ├─ коррекция/отмена уже переданного события ─▶ MANUAL
    └─ событие учёта отменено до отправки ─▶ CANCELLED
```

`SUBMITTED` — исторический статус, сейчас не выставляется.

**Повторы при ошибке:** задержки 1 мин, 5 мин, 30 мин, 2 ч, 6 ч, 12 ч, 12 ч
(`OutboxEvent.RETRY_DELAYS`); после 8-й неудачи (`max_attempts=8`, около
1,5 суток) событие переходит в DEAD_LETTER и ждёт оператора.

**`HERRIOT_ENABLED` — главный выключатель отправки.** При `False` (так без
`.env`) задачи не отправляют ничего: события остаются в PENDING и уйдут после
включения. Ничего не теряется и не помечается «отправленным».

### 1.3. Идентификаторы

- **`OutboxEvent.idempotency_key`** → `localTransactionId` в SOAP-теле:
  повторная отправка той же заявки не создаёт дубль в ВетИС. При повторе
  REJECTED/EXPIRED создаётся новый ключ (новая заявка).
- **`VetisEntityRef.entity_guid`** — постоянный GUID сущности в ВетИС.
- **`VetisEntityRef.record_uuid`** — версионный UUID записи, меняется при
  каждом `ModifyXxx`; по нему сверка обнаруживает внешние изменения.

---

## 2. Onboarding: включение боевой интеграции

### 2.1. Что нужно заранее от заказчика

- [ ] Учётная запись ВетИС.API (username + password) с правами на операции
      `AMS.HRT.*` и справочники.
- [ ] `apiKey` и `issuerId` организации (выдаёт Россельхознадзор).
- [ ] Доступ к тестовому контуру T2 для приёмочного тестирования.
- [ ] IP-адрес сервера для whitelist у ВетИС.

### 2.2. Конфигурация

| `VETIS_ENV` | Когда использовать |
|---|---|
| `mock` | Разработка, CI, демонстрация без интернета. Реквизиты не нужны |
| `t2` | Тестовый контур ВетИС — до приёмочного тестирования |
| `prod` | Боевой контур — после подтверждения заказчика |

```dotenv
VETIS_ENV=t2
# ОБЯЗАТЕЛЕН, НЕ выводится из VETIS_ENV:
#   t2   — https://api2.vetrf.ru:8002/platform/services/2.1/ApplicationManagementService
#   prod — https://api.vetrf.ru/platform/services/2.1/ApplicationManagementService
VETIS_BASE_URL=https://api2.vetrf.ru:8002/platform/services/2.1/ApplicationManagementService
VETIS_USERNAME=farm-user
VETIS_PASSWORD=...                    # не коммитить
VETIS_API_KEY=...
VETIS_ISSUER_ID=...
VETIS_TIMEOUT=30                      # секунд на HTTP-вызов
HERRIOT_ENABLED=True                  # главный выключатель отправки
VETIS_MOCK_SCENARIO=happy             # только для mock: happy|slow|reject|fault|validate
```

Точные адреса сервисов уточняйте в документации ВетИС.API. Если `VETIS_ENV`
и адрес указывают на разные контуры, при старте `web` выводится
предупреждение `integration.W002`/`W003`; при `VETIS_ENV=mock` и включённой
отправке — `integration.W001` (данные уходят в симулятор).

После изменения: `docker compose up -d`.

### 2.3. Чек-лист запуска на T2

> **Ограничение выпуска.** SOAP-клиент справочников Цербера (`SoapDictionaryClient`)
> — заглушка: формат ответов нужно отладить на T2. Пока он не реализован,
> шаг 2 завершается ошибкой, а события, которым нужен GUID из справочника,
> остаются в очереди с ошибкой «Справочник не загружен» и отправятся после
> первой успешной загрузки.

1. `docker compose exec web python manage.py check --deploy` — без предупреждений `integration.*`.
2. `docker compose exec web python manage.py refresh_vetis_dictionaries`.
3. Создать в интерфейсе тестовое животное и взвешивание. На странице
   «Синхронизация → Очередь отправки» (`/sync/outbox/`, вкладка «В очереди»)
   событие проходит PENDING → AWAITING_RESULT за ≤ 1–2 минуты и затем SENT.
4. В «Журнале синхронизации» (`/admin/` → SyncLog или API `sync-logs/`)
   нет ошибок за последние 15 минут.
5. В `VetisEntityRef` появилась запись с `entity_guid` (через `/admin/`
   суперпользователем или `manage.py shell`).

### 2.4. Чек-лист перехода на prod

- [ ] `VETIS_ENV=prod` и боевой `VETIS_BASE_URL` (проверка: `check --deploy`).
- [ ] При переключении включить режим обслуживания хозяйства
      (`set_maintenance --tenant <uuid>`), чтобы сотрудники не вносили
      события; фоновые задачи при этом продолжают работать.
- [ ] `refresh_vetis_dictionaries`.
- [ ] Снять режим обслуживания (`set_maintenance --tenant <uuid> --off`).
- [ ] Первые 48 часов следить за вкладкой «Проблемы» на `/sync/outbox/`.

---

## 3. Эксплуатация

### 3.1. Ежедневный мониторинг

- **`/sync/outbox/`, вкладка «Проблемы»** — события DEAD_LETTER, REJECTED,
  EXPIRED, MANUAL, FAILED. Норма — пусто. Там же — открытые конфликты сверки.
- **Уведомления** администраторам: `dead_letter_notify` (ежечасно) и
  проверка сервера «N событий не отправлены в ВетИС дольше 48 ч».
- **`/api/health/`** проверяет БД, Redis и Celery; доступность ВетИС не
  проверяется (это внешняя система — её сбои видны по росту очереди).

### 3.2. Инструменты оператора

| Действие | Где |
|---|---|
| Повторить событие | кнопка «Повторить» на `/sync/outbox/`; admin-действие «Повторить выбранные» (OutboxEvent); `manage.py vetis_retry --id <uuid>` или `--status dead_letter [--tenant <uuid>] [--dry-run]` |
| Закрыть MANUAL после ручного внесения в ВетИС | кнопка «Внесено вручную» на `/sync/outbox/` (с примечанием) |
| Решить конфликт сверки | `/sync/outbox/`: «Оставить нашу», «Принять ВетИС», «Игнорировать» (с примечанием); также `/admin/` → ReconciliationConflict |

Что делает «Повторить» (`services.retry_outbox_event`):

- DEAD_LETTER / FAILED → снова в очередь с тем же `localTransactionId`;
- REJECTED / EXPIRED → снова в очередь как **новая** заявка (новый ключ);
- MANUAL после сбоя сохранения ответа → ответ ВетИС применяется заново;
- MANUAL коррекции/отмены уже переданного события — повтор невозможен:
  изменение вносится в ВетИС вручную, затем «Внесено вручную».

### 3.3. Типовые проблемы

**DEAD_LETTER «Неизвестный тип события»** — нет `OperationSpec` для
`event_type`. Добавить операцию (§5), затем «Повторить».

**DEAD_LETTER / ошибка контракта (обязательное поле пусто, нет GUID)** —
данные животного неполные или связанная сущность ещё не зарегистрирована в
ВетИС. Исправить данные, дождаться регистрации связанной сущности, «Повторить».

**Массовый `VetisAuthError`** — истёк пароль (сменить в ЛК ВетИС и
`VETIS_PASSWORD`) или расхождение часов сервера более 5 минут: WS-Security
digest становится недействительным (`timedatectl status`, включить chrony/NTP).

**EXPIRED** — за 3 дня опрос не получил результат (длительная недоступность
ВетИС). «Повторить» отправит новую заявку.

**Конфликт сверки** — запись изменена в ВетИС извне. Сравнить локальную
карточку с `remote_payload`; если верна ВетИС — перенести правки в карточку
животного событием (коррекция/перемещение) и выбрать «Принять ВетИС»; если
верна локальная — «Оставить нашу» и внести исправление в ВетИС.

### 3.4. Плановые работы

`set_maintenance --tenant <uuid>` запрещает запись сотрудникам (web и API
отвечают 503), но фоновая отправка продолжает работать — уже созданные
события уйдут. Чтобы остановить и отправку, задайте `HERRIOT_ENABLED=False`
(события будут копиться в PENDING) и `docker compose up -d`.

### 3.5. Отладка SOAP-трафика

`VetisOutboxProcessor` пишет каждую фазу обмена (submit, poll) в `SyncLog`:
операция, статус, `applicationId`, ошибка, усечённые запрос и ответ; сверка
пишет свои записи туда же. Полные конверты не логируются: в них
персональные данные и digest пароля. Для разбора на тестовом контуре
используйте `VETIS_ENV=t2` и `SyncLog`.

---

## 4. Локальная разработка

Порядок установки — README, «Локальная разработка» (Windows: Celery с
`--pool=solo`, команды запускать в отдельных терминалах, а не через `&`).
Для интеграции достаточно `VETIS_ENV=mock`:

```bash
python manage.py refresh_vetis_dictionaries
```

```bash
celery -A config worker -l info -Q default --pool=solo
```

```bash
celery -A config beat -l info --scheduler django_celery_beat.schedulers:DatabaseScheduler
```

Пользователь для входа — `seed_test_data` или `init_farm` (у
`createsuperuser` нет хозяйства, он подходит только для `/admin/`).

Тесты (без интернета, через `MockVetisClient`; часы симулятора подменяются
в тестах, sleep не нужен):

```bash
pytest apps/integration
```

```bash
pytest apps/integration --cov=apps.integration
```

---

## 5. Расширение реестра операций

Чтобы добавить новый тип события (например, `enterprise.updated`):

1. Pydantic-схема payload — `apps/integration/mappers/herriot.py`
   (обязательные поля — без значений по умолчанию: строгий контракт).
2. В `apps/integration/operations/herriot.py`:
   - `_build_xxx(payload)` через `_contract(Model, payload)` и
     `_entity_guid(type, id)` (GUID только из `VetisEntityRef`);
   - при необходимости `_on_xxx_completed(event, poll_result)` — сохранение
     GUID/UUID из ответа (XML разбирается `safe_fromstring`);
   - регистрация `OperationSpec` через `register_operation()`.
3. Тесты: схема — `test_herriot_mapper.py`, сценарий целиком —
   `test_vetis_processor.py`.
4. Описать операцию в этом документе.

---

## 6. Безопасность

- Пароль ВетИС — только в окружении (`VETIS_PASSWORD`) или файле секрета;
  в конверт попадает лишь digest. `UsernameToken.as_dict()` не возвращает
  digest для логов; пароль нигде не логируется.
- Nonce — `os.urandom(16)`; `Created` — UTC с миллисекундами. Расхождение
  часов более ±5 минут — отказ ВетИС.
- Ответы ВетИС разбираются явным `etree.XMLParser(resolve_entities=False,
  no_network=True, load_dtd=False)` (`transport/envelope.safe_fromstring`) —
  защита от XXE; тест `test_vetis_xml_parser_does_not_expand_external_entities`.
- Ответ, не являющийся XML (HTML-страница прокси, обрыв), — транспортная
  ошибка с повтором, а не падение задачи.

---

## 7. FAQ

**Почему не `zeep`?** WSDL Хорриот подтягивает десятки схем; `zeep` на нём
медленный и плохо работает с UsernameToken Digest. Ручная сборка на `lxml` +
`httpx` компактна и прозрачна.

**Что если ВетИС недоступен час / день?** События ждут в очереди: первая
отправка повторяется по графику (1 мин … 12 ч), всего около 1,5 суток; затем
DEAD_LETTER и уведомление администратору — «Повторить» после восстановления
ВетИС. Если ВетИС принял заявку, но результат не получен за 3 дня — EXPIRED,
тоже «Повторить». Чтобы на время плановой недоступности ВетИС ничего не
уходило в DEAD_LETTER, выключите отправку (`HERRIOT_ENABLED=False`) —
события будут копиться без попыток.

**Что стало с `HerriotAdapter` (REST)?** Удалён: реальный протокол — SOAP/AMS.
Код вызывает `create_outbox_event(tenant, event_type, payload)`; контракт
payload — pydantic-схемы в `apps/integration/mappers/herriot.py`.
