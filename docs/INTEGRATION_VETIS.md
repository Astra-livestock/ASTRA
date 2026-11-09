# Интеграция с ВетИС.API (Хорриот / Цербер / Меркурий)

Практическое руководство по развёртыванию и эксплуатации модуля
`apps.integration`. Состоит из трёх частей:

1. **Архитектурный обзор** — схема компонентов и поток данных.
2. **Onboarding** — что нужно сделать, чтобы включить боевую интеграцию у заказчика.
3. **Эксплуатация** — дежурство, диагностика, восстановление.

Спецификации протокола — в `docs/ARCHITECTURE_v4.5.md`, раздел «Интеграция ВетИС».

---

## 1. Архитектурный обзор

### 1.1. Слои

```
 ┌──────────────────────────────────────────────────────────┐
 │                   Django-приложение                      │
 │                                                          │
 │  signals.py  ─┐                                          │
 │  admin-ui   ──┤→  services.create_outbox_event()         │
 │  web-views  ──┘        │                                 │
 │                        ▼                                 │
 │                 OutboxEvent (PENDING)                    │
 │                        │                                 │
 │   ┌────────────────────┴──────────────────────┐          │
 │   │                                           │          │
 │   ▼                                           ▼          │
 │ tasks.outbox_retry                 tasks.outbox_poll_results
 │ (submit-фаза AMS)                  (polling-фаза AMS)   │
 │   │                                           │          │
 │   ▼                                           ▼          │
 │                   VetisOutboxProcessor                   │
 │                          │                               │
 │                          ▼                               │
 │   transport.VetisClient (ABC)                            │
 │    ├─ MockVetisClient    (VETIS_ENV=mock)                │
 │    └─ SoapVetisClient    (VETIS_ENV=t2 / prod)           │
 └──────────────────────────────────────────────────────────┘
```

Дополнительные потоки:

- **Reconciliation** (`tasks.reconcile_vetis_changes`, раз в час) тянет
  `GetXxxChangesList`, применяет изменения к `VetisEntityRef`,
  создаёт `ReconciliationConflict` при расхождении record_uuid.
- **Кэш справочников** (`tasks.refresh_vetis_dictionaries`, раз в сутки)
  заполняет `VetisDictionaryEntry` из Цербер.API (или mock-data в dev).

### 1.2. State-machine OutboxEvent

```
  PENDING ──submit OK──► AWAITING_RESULT ──poll COMPLETED──► SENT
     │                        │                                  
     │                        ├──poll REJECTED──► REJECTED       
     │                        │                                  
     │                        └──TTL 3 дня──► EXPIRED            
     │                                                            
     ├──retryable error──► FAILED (backoff 60s→12h)               
     │                        │                                   
     │                        └──max attempts──► DEAD_LETTER      
     │                                                            
     └──permanent error (auth, XSD, unknown)──► DEAD_LETTER       
```

### 1.3. Идентификаторы

- **`OutboxEvent.idempotency_key`** — `localTransactionId` в SOAP-теле.
  Гарантирует: повторный submit не создаёт дубль в ВетИС.
- **`VetisEntityRef.entity_guid`** — постоянный GUID сущности в ВетИС.
  Используется навсегда (при удалении сущности в ВетИС GUID может
  остаться в истории).
- **`VetisEntityRef.record_uuid`** — версионный UUID записи. Меняется
  при каждом `ModifyXxx` и используется reconciliation для детекции
  внешних изменений.

---

## 2. Onboarding: включение боевой интеграции

### 2.1. Что нужно заранее от заказчика

- [ ] Учётная запись в ВетИС.API (username + password) с правами на операции:
      `AMS.HRT.1.*`, `AMS.HRT.2.*`, `AMS.HRT.3.*`, `DictionaryService.getXxx`.
- [ ] `apiKey` и `issuerId` организации (выдаются Россельхознадзором при
      подписании соглашения).
- [ ] Подтверждение доступа к T2-контуру для интеграционного тестирования
      (перед боевым подключением).
- [ ] IP-адрес, с которого будет идти трафик (для whitelist у ВетИС).

### 2.2. Конфигурация

Переключатель режима — `VETIS_ENV`:

| Значение | Когда использовать                                                                 |
|----------|--------------------------------------------------------------------------------------|
| `mock`   | Разработка, CI, демо без интернета. Креды не нужны.                                  |
| `t2`     | Тестовый контур ВетИС. Используется до приёмочного тестирования.                     |
| `prod`   | Боевой контур. Переключение требует подтверждения заказчика и снятия `maintenance_mode`. |

Полный список переменных окружения (см. `.env.example`):

```dotenv
# --- Основное ---
VETIS_ENV=prod
VETIS_BASE_URL=https://api2.vetrf.ru:8002
VETIS_USERNAME=farm-user
VETIS_PASSWORD=...                    # НЕ коммитить; выдаёт Россельхознадзор
VETIS_API_KEY=...
VETIS_ISSUER_ID=...
VETIS_TIMEOUT=30                      # секунд на HTTP-вызов

# --- Опционально (для mock) ---
VETIS_MOCK_SCENARIO=happy             # happy|slow|reject|fault|validate

# --- Legacy алиасы (backwards compat) ---
HERRIOT_ENABLED=True
```

После изменения значений — перезапустить `web` и `celery` контейнеры.

### 2.3. Чек-лист запуска на T2

1. **Миграции:** `python manage.py migrate`.
2. **Справочники:** `python manage.py refresh_vetis_dictionaries` (в mock-режиме
   вернёт фиксированный набор; в t2/prod — обратится к Цербер.API).
3. **Healthcheck:** в admin → раздел «Мониторинг» → карточка ВетИС.API
   должна показать «online».
4. **Тестовое событие:** создать в админке «Тестовое животное», убедиться:
   - OutboxEvent переходит PENDING → AWAITING_RESULT за ≤30 секунд;
   - через 1–5 минут событие становится SENT;
   - в VetisEntityRef появляется запись с заполненным entity_guid.
5. **SyncLog:** в админке «Журнал синхронизации» не должно быть записей
   со status=error за последние 15 минут.
6. **Приёмочные сценарии:** прогнать `test_integration.py` против T2
   (переменная окружения `VETIS_ENV=t2`) — опционально, для smoke-теста.

### 2.4. Чек-лист перехода на prod

- [ ] `VETIS_ENV=prod`.
- [ ] Проверить, что `VETIS_BASE_URL` смотрит на боевой контур.
- [ ] Убедиться, что `tenant.maintenance_mode=True` в момент переключения
      (предотвращает случайные события в момент прогрева кэша).
- [ ] Прогнать `refresh_vetis_dictionaries` заново.
- [ ] Снять maintenance_mode.
- [ ] Мониторить DLQ первые 48 часов.

---

## 3. Эксплуатация

### 3.1. Ежедневный мониторинг

Куда смотреть:

- **Admin → OutboxEvent**, фильтр `status=dead_letter` или `rejected` или `expired`.
  Норма — 0. Иначе см. §3.3.
- **Admin → ReconciliationConflict**, фильтр `status=open`. Норма —
  обнаруженные конфликты разрешаются оператором в течение рабочего дня.
- **Health dashboard** (`/admin/health/`) — показывает последние результаты
  `healthcheck()` для каждой интеграции.

Автоматические уведомления:

- `tasks.dead_letter_notify` — каждый час собирает DLQ/rejected/expired по
  tenant'ам и рассылает нотификацию admin-пользователям.
- `tasks.reconcile_vetis_changes` — раз в час; тихо логирует статистику.

### 3.2. Типовые проблемы и восстановление

#### DLQ с причиной «unknown event_type»

Сигнал на событие, которого нет в реестре операций. Или разработчик
забыл зарегистрировать `OperationSpec`, или поступает событие из
legacy-кода. Лечение — добавить `OperationSpec` в
`apps/integration/operations/<service>.py`.

#### DLQ с причиной «Обязательное поле X пусто»

Payload пришёл неполным (валидатор `_req` в маппере упал). Нужно
исправить источник события (signal / view) и вручную
ретранслировать: `event.retry()` в admin-action.

#### Массовый `VetisAuthError`

WS-Security UsernameToken Digest может сломаться по двум причинам:
- истёкший пароль (надо сменить в ВетИС ЛК + обновить `VETIS_PASSWORD`);
- рассинхронизация NTP (расхождение >5 минут между сервером и ВетИС
  делает digest невалидным). `timedatectl status`, включить chrony/ntpd.

#### `EXPIRED` события

ВетИС.API хранит результат заявки 3 дня. Если за это время polling не
добрался до COMPLETED — обычно причина в длительной недоступности AMS
(более 3 дней). Надо пересоздать событие: admin-action «Reset & retry»
создаёт новый OutboxEvent с тем же payload и новым idempotency_key.

#### `ReconciliationConflict.status=open`

Оператор должен:
1. Открыть карточку конфликта, сравнить `local_record_uuid` vs `remote_payload`.
2. Если локальная версия верна → статус `resolved_local`, инициировать
   `ModifyXxx` чтобы «протолкнуть» нашу версию в ВетИС.
3. Если верна ВетИС-версия → статус `resolved_remote`, правки в локальной
   карточке животного переносятся вручную.

### 3.3. Плановая «полка» (maintenance)

- Выставить `tenant.maintenance_mode = True` → все новые события
  создаются как PENDING, но `outbox_retry` их пропускает.
- Дождаться, пока AWAITING_RESULT-очередь опустеет (см. admin).
- Провести работы.
- Снять maintenance_mode.

### 3.4. Отладка SOAP-трафика

В `SoapVetisClient._post` все запросы/ответы логируются в `SyncLog`
с усечённым телом. Для глубокой отладки включить
`VETIS_DEBUG_DUMP_ENVELOPES=True` (логирует полный XML в structlog;
использовать только в staging — в production это утечка PII и
password digest в логах).

---

## 4. Локальная разработка

```bash
# 1. venv + зависимости
python -m venv venv
source venv/Scripts/activate     # Windows Git Bash
pip install -r requirements.txt

# 2. .env (скопировать из .env.example, VETIS_ENV=mock)
cp .env.example .env

# 3. Миграции + суперюзер
python manage.py migrate
python manage.py createsuperuser

# 4. Словари
python manage.py refresh_vetis_dictionaries

# 5. Celery (опционально, для polling)
celery -A config worker -l info &
celery -A config beat -l info &

# 6. Сервер
python manage.py runserver
```

Тесты:

```bash
pytest apps/integration/tests/ -v       # модульные
pytest --cov=apps.integration           # с покрытием
```

Все тесты должны проходить без интернета (используется MockVetisClient).

---

## 5. Расширение реестра операций

Чтобы добавить новый тип события (например, `enterprise.updated`):

1. Создать pydantic-схему в `apps/integration/mappers/herriot.py`.
2. В `apps/integration/operations/herriot.py`:
   - Написать `_build_xxx(payload: dict) -> str` (использовать `_req`/`_opt`).
   - При необходимости — `_on_xxx_completed(event, poll_result)`
     для обработки GUID/UUID из ответа.
   - Зарегистрировать `OperationSpec` через `register_operation()`.
3. Написать тесты в `apps/integration/tests/test_herriot_mapper.py`
   (схема) и добавить сценарий в `test_vetis_processor.py` (end-to-end).
4. Обновить раздел «Операции Хорриот» в `docs/ARCHITECTURE_v4.5.md`.

---

## 6. Безопасность

- Пароль ВетИС хранится только в переменной окружения и в `WsseToken.password`
  (объект живёт менее 1 секунды в памяти). Нигде не логируется:
  `UsernameToken.as_dict()` специально не возвращает поле `password`.
- Nonce генерируется из `os.urandom(16)` — криптостойкий источник.
- `Created` в токене — UTC с миллисекундной точностью. Расхождение часов
  более ±5 минут приводит к отклонению токена со стороны ВетИС.
- Входящий XML парсится через `lxml` с `resolve_entities=False`
  (см. `transport.envelope`) — защита от XXE-атак.

---

## 7. FAQ

**Q: Почему не использовать `zeep` (Python SOAP-клиент)?**
A: WSDL Хорриот подтягивает десятки CDM-схем, `zeep` на нём запускается
долго и плохо дружит с WS-Security UsernameToken Digest. Ручная сборка
на `lxml` + `httpx` — ~200 строк, прозрачна и полностью под контролем.

**Q: Что если ВетИС недоступен час / день?**
A: Все события копятся в OutboxEvent. `outbox_retry` продолжает пробовать
с exponential backoff до 12 часов на попытку. Как только сервис
восстанавливается — все события уходят в течение ~10 минут.
TTL poll-фазы — 3 дня. Если ВетИС недоступен более 3 дней, события
переходят в EXPIRED и требуют ручного retry.

**Q: Как мигрировать с предыдущего REST-стаба (`HerriotAdapter`)?**
A: На этапе 1.5 → 2.0 адаптер удалён. Код, который вызывал
`HerriotAdapter.register_animal(...)`, надо перевести на
`create_outbox_event(tenant, event_type='animal.created', payload=...)`.
Контракт payload совпадает с pydantic-схемами в `apps/integration/mappers/herriot.py`.
