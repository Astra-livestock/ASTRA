[Русский](../INTEGRATION_VETIS.md) | **English**

# VetIS.API integration (Herriot / Cerberus)

A practical guide to deploying and operating the `apps.integration` module.
VetIS is the Russian state veterinary information system; Herriot is its animal
registry and Cerberus its reference data service. The guide has three parts:

1. **Architecture overview** — components, data flow, the AMS protocol.
2. **Onboarding** — what to do to enable the production integration for a customer.
3. **Operations** — monitoring, diagnostics, recovery.


---

## 1. Architecture overview

### 1.1. Layers

```
 record (weighing, transfer, culling, vet action, identifier)
        │  same database transaction
        ▼
 signals.py → mappers (pydantic: strict contract) → services.create_outbox_event()
        │
        ▼
 OutboxEvent (PENDING) ──────────────────────────────────────────────┐
        │ celery-beat, once a minute                                 │
        ▼                                                            ▼
 tasks.outbox_retry  (submit phase)                 tasks.outbox_poll_results (poll phase)
        │  the event is leased by a conditional UPDATE, HTTP runs outside the transaction
        ▼                                                            ▼
                         VetisOutboxProcessor
                                 │  OperationSpec (AMS.HRT.* operations)
                                 ▼
             transport.VetisClient
              ├─ MockVetisClient   (VETIS_ENV=mock — built-in simulator)
              └─ SoapVetisClient   (VETIS_ENV=t2 / prod — SOAP 1.1 + WS-Security)
```

The protocol is the two-phase **AMS** (Application Management Service):

1. `submitApplicationRequest` — an application with a `localTransactionId`; the response is an `applicationId`;
2. `receiveApplicationResultRequest` — polling for the result by `applicationId`
   until the status becomes `COMPLETED` or `REJECTED`. VetIS keeps the result for 3 days.

The application body is built by hand (`lxml`) and signed with a WS-Security
UsernameToken (PasswordDigest); the GUIDs of related entities come only from
`VetisEntityRef` (never local UUIDs).

Additional flows:

- **Reconciliation** (`tasks.reconcile_vetis_changes`, hourly at :20) requests
  `GetXxxChangesList`, updates `VetisEntityRef` and creates a
  `ReconciliationConflict` if a record was changed in VetIS from outside.
- **Dictionaries** (`tasks.refresh_vetis_dictionaries`, daily at 03:15)
  fill `VetisDictionaryEntry` (a fixed set in mock mode).
- **Notifications** (`tasks.dead_letter_notify`, hourly) tell administrators
  about events in DEAD_LETTER / REJECTED / EXPIRED / MANUAL.

### 1.2. OutboxEvent states

```
 PENDING ──submit OK──▶ AWAITING_RESULT ──poll COMPLETED──▶ SENT
    │  ▲                   ├─ ACCEPTED / IN_PROCESS → poll again
    │  │                   ├─ poll REJECTED ─────────────▶ REJECTED
    │  │                   ├─ 3-day TTL expired ─────────▶ EXPIRED
    │  │                   └─ the response could not be saved ▶ MANUAL
    │  └── "Retry" (operator)
    ├─ temporary error ─▶ FAILED ─(scheduled retry)─▶ … ─ 8th failure ─▶ DEAD_LETTER
    ├─ correction/cancellation of an already sent record ─▶ MANUAL
    └─ the record was cancelled before sending ─▶ CANCELLED
```

`SUBMITTED` is a legacy status and is no longer set.

**Retries on error:** delays of 1 min, 5 min, 30 min, 2 h, 6 h, 12 h, 12 h
(`OutboxEvent.RETRY_DELAYS`); after the 8th failure (`max_attempts=8`, about
1.5 days) the event moves to DEAD_LETTER and waits for an operator.

**`HERRIOT_ENABLED` is the master switch for sending.** With `False` (the value
without `.env`) the tasks send nothing: events stay in PENDING and are sent once
it is enabled. Nothing is lost and nothing is marked as "sent".

### 1.3. Identifiers

- **`OutboxEvent.idempotency_key`** → `localTransactionId` in the SOAP body:
  resending the same application does not create a duplicate in VetIS. A retry
  of REJECTED/EXPIRED creates a new key (a new application).
- **`VetisEntityRef.entity_guid`** — the persistent GUID of the entity in VetIS.
- **`VetisEntityRef.record_uuid`** — the versioned UUID of the record; it changes
  on every `ModifyXxx`, and reconciliation uses it to detect external changes.

---

## 2. Onboarding: enabling the production integration

### 2.1. What you need from the customer in advance

- [ ] A VetIS.API account (username + password) with permissions for the
      `AMS.HRT.*` operations and the dictionaries.
- [ ] The organization's `apiKey` and `issuerId` (issued by Rosselkhoznadzor).
- [ ] Access to the T2 test environment for acceptance testing.
- [ ] The server's IP address for the VetIS allowlist.

### 2.2. Configuration

| `VETIS_ENV` | When to use |
|---|---|
| `mock` | Development, CI, demos without internet access. No credentials needed |
| `t2` | The VetIS test environment — until acceptance testing is done |
| `prod` | Production — after the customer confirms |

```dotenv
VETIS_ENV=t2
# REQUIRED, NOT derived from VETIS_ENV:
#   t2   — https://api2.vetrf.ru:8002/platform/services/2.1/ApplicationManagementService
#   prod — https://api.vetrf.ru/platform/services/2.1/ApplicationManagementService
VETIS_BASE_URL=https://api2.vetrf.ru:8002/platform/services/2.1/ApplicationManagementService
VETIS_USERNAME=farm-user
VETIS_PASSWORD=...                    # never commit it
VETIS_API_KEY=...
VETIS_ISSUER_ID=...
VETIS_TIMEOUT=30                      # seconds per HTTP call
HERRIOT_ENABLED=True                  # master switch for sending
VETIS_MOCK_SCENARIO=happy             # mock only: happy|slow|reject|fault|validate
```

Check the exact service addresses in the VetIS.API documentation. If `VETIS_ENV`
and the address point to different environments, `web` prints the warning
`integration.W002`/`W003` at startup; with `VETIS_ENV=mock` and sending enabled —
`integration.W001` (data goes to the simulator).

After a change: `docker compose up -d`.

### 2.3. T2 launch checklist

> **Release limitation.** The SOAP client for the Cerberus dictionaries
> (`SoapDictionaryClient`) is a stub: the response format has to be debugged on
> T2. Until it is implemented, step 2 fails, and events that need a GUID from a
> dictionary stay in the queue with the "Dictionary is not loaded" error; they
> are sent after the first successful load.

1. `docker compose exec web python manage.py check --deploy` — no `integration.*` warnings.
2. `docker compose exec web python manage.py refresh_vetis_dictionaries`.
3. Create a test animal and a weighing in the interface. On the
   "VetIS exchange" page (`/sync/outbox/`, the "Queued" tab) the event goes
   PENDING → AWAITING_RESULT within 1–2 minutes and then SENT.
4. The sync log (`/admin/` → SyncLog, or the `sync-logs/` API) shows no errors
   for the last 15 minutes.
5. A `VetisEntityRef` record with an `entity_guid` has appeared (check in
   `/admin/` as a superuser or with `manage.py shell`).

### 2.4. Switching to production

- [ ] `VETIS_ENV=prod` and the production `VETIS_BASE_URL` (check: `check --deploy`).
- [ ] During the switch, enable the farm's maintenance mode
      (`set_maintenance --tenant <uuid>`) so that staff do not enter records;
      background tasks keep running.
- [ ] `refresh_vetis_dictionaries`.
- [ ] Turn maintenance mode off (`set_maintenance --tenant <uuid> --off`).
- [ ] Watch the "Problems" tab on `/sync/outbox/` for the first 48 hours.

---

## 3. Operations

### 3.1. Daily monitoring

- **`/sync/outbox/`, the "Problems" tab** — events in DEAD_LETTER, REJECTED,
  EXPIRED, MANUAL, FAILED. It should be empty. Open reconciliation conflicts are
  shown there too.
- **Notifications** to administrators: `dead_letter_notify` (hourly) and the
  server check "N events have not been sent to VetIS for more than 48 h".
- **`/api/health/`** checks the database, Redis and Celery; VetIS availability is
  not checked (it is an external system — its outages show up as a growing queue).

### 3.2. Operator tools

| Action | Where |
|---|---|
| Retry an event | the "Retry" button on `/sync/outbox/`; the admin action "Retry the selected events" (OutboxEvent); `manage.py vetis_retry --id <uuid>` or `--status dead_letter [--tenant <uuid>] [--dry-run]` |
| Close a MANUAL event after entering it in VetIS by hand | the "Entered manually" button on `/sync/outbox/` (with a note) |
| Resolve a reconciliation conflict | `/sync/outbox/`: "Keep ours", "Accept VetIS", "Ignore" (with a note); also `/admin/` → ReconciliationConflict |

What "Retry" does (`services.retry_outbox_event`):

- DEAD_LETTER / FAILED → back to the queue with the same `localTransactionId`;
- REJECTED / EXPIRED → back to the queue as a **new** application (a new key);
- MANUAL after a failure to save the response → the VetIS response is applied again;
- MANUAL for a correction/cancellation of an already sent record — a retry is
  impossible: the change is entered in VetIS by hand, then "Entered manually".

### 3.3. Typical problems

**DEAD_LETTER "Unknown event type"** — there is no `OperationSpec` for the
`event_type`. Add the operation, then "Retry".

**DEAD_LETTER / contract error (a required field is empty, no GUID)** — the
animal's data is incomplete or a related entity is not registered in VetIS yet.
Fix the data, wait for the related entity to be registered, then "Retry".

**Mass `VetisAuthError`** — the password has expired (change it in the VetIS
account and in `VETIS_PASSWORD`), or the server clock is off by more than
5 minutes, which invalidates the WS-Security digest (`timedatectl status`,
enable chrony/NTP).

**EXPIRED** — polling did not get a result within 3 days (VetIS was unavailable
for a long time). "Retry" sends a new application.

**Reconciliation conflict** — a record was changed in VetIS from outside. Compare
the local card with `remote_payload`; if VetIS is right, carry the changes over
to the animal card with an event (correction/transfer) and choose
"Accept VetIS"; if the local data is right, choose "Keep ours" and fix the
record in VetIS.

### 3.4. Planned maintenance

`set_maintenance --tenant <uuid>` blocks changes by staff (web and API return
503), but background sending keeps working — events already created are sent.
To stop sending too, set `HERRIOT_ENABLED=False` (events pile up in PENDING)
and run `docker compose up -d`.

### 3.5. Debugging SOAP traffic

`VetisOutboxProcessor` writes every exchange phase (submit, poll) to `SyncLog`:
the operation, status, `applicationId`, error, and truncated request and
response; reconciliation writes its records there too. Full envelopes are not
logged: they contain personal data and the password digest. For analysis on
the test environment use `VETIS_ENV=t2` and `SyncLog`.

---

## 4. Local development

Installation steps are in [DEVELOPMENT.md](DEVELOPMENT.md#local-development) (Windows: Celery
with `--pool=solo`; run the commands in separate terminals rather than with `&`).
`VETIS_ENV=mock` is enough for the integration:

```bash
python manage.py refresh_vetis_dictionaries
```

```bash
celery -A config worker -l info -Q default --pool=solo
```

```bash
celery -A config beat -l info --scheduler django_celery_beat.schedulers:DatabaseScheduler
```

A user to sign in with comes from `seed_test_data` or `init_farm`
(`createsuperuser` has no farm and is suitable only for `/admin/`).

Tests (no internet, via `MockVetisClient`; the simulator clock is replaced in
tests, no sleeping needed):

```bash
pytest apps/integration
```

```bash
pytest apps/integration --cov=apps.integration
```

---

## 5. Extending the operation registry

To add a new event type (for example, `enterprise.updated`):

1. A Pydantic payload schema in `apps/integration/mappers/herriot.py`
   (required fields have no defaults: a strict contract).
2. In `apps/integration/operations/herriot.py`:
   - `_build_xxx(payload)` via `_contract(Model, payload)` and
     `_entity_guid(type, id)` (GUIDs only from `VetisEntityRef`);
   - if needed, `_on_xxx_completed(event, poll_result)` to store the GUID/UUID
     from the response (XML is parsed with `safe_fromstring`);
   - register the `OperationSpec` with `register_operation()`.
3. Tests: the schema in `test_herriot_mapper.py`, the whole scenario in
   `test_vetis_processor.py`.
4. Describe the operation in this document (both languages).

---

## 6. Security

- The VetIS password lives only in the environment (`VETIS_PASSWORD`) or a secret
  file; only the digest goes into the envelope. `UsernameToken.as_dict()` does
  not return the digest for logs; the password is never logged.
- The nonce is `os.urandom(16)`; `Created` is UTC with milliseconds. A clock skew
  beyond ±5 minutes makes VetIS reject the request.
- VetIS responses are parsed with an explicit `etree.XMLParser(resolve_entities=False,
  no_network=True, load_dtd=False)` (`transport/envelope.safe_fromstring`) —
  XXE protection; test `test_vetis_xml_parser_does_not_expand_external_entities`.
- A response that is not XML (a proxy HTML page, a dropped connection) is a
  transport error with a retry, not a task crash.

---

## 7. FAQ

**Why not `zeep`?** The Herriot WSDL pulls in dozens of schemas; `zeep` is slow
with it and handles UsernameToken Digest poorly. Building the envelope by hand
with `lxml` + `httpx` is compact and transparent.

**What if VetIS is down for an hour / a day?** Events wait in the queue: the first
submission is retried on schedule (1 min … 12 h), about 1.5 days in total; then
DEAD_LETTER and a notification to the administrator — "Retry" after VetIS is
back. If VetIS accepted the application but the result did not arrive within
3 days — EXPIRED, also "Retry". To keep events out of DEAD_LETTER during planned
VetIS downtime, turn sending off (`HERRIOT_ENABLED=False`) — events will pile up
without attempts.

**What happened to `HerriotAdapter` (REST)?** It was removed: the real protocol
is SOAP/AMS. Code calls `create_outbox_event(tenant, event_type, payload)`; the
payload contract is the pydantic schemas in `apps/integration/mappers/herriot.py`.
