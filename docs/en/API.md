[Русский](../API.md) | **English**

# REST API

## API map

206 paths and 357 operations under `/api/`. Interactive documentation: Swagger at **`/api/docs/`** (after sign-in). The schema is served at `/api/schema/` and stored in [docs/openapi.yaml](../openapi.yaml).

**General rules:**

- Sign in: `POST /api/auth/login/` with `{"email", "password"}` → `access` (8 h) and `refresh` (7 days); then send the header `Authorization: Bearer <access>`. Sign out with `POST /api/auth/logout/`, which revokes both the refresh token and the current access token.
- Permissions follow the role matrix: `read` for GET, `write` for changes; service roles work only with a token signed by a separate key.
- Errors: `{"detail": "..."}` or `{"field": ["..."]}`. Status codes:
  - 400 — invalid data (including an invalid UUID in a filter);
  - 401 — the token is missing or revoked;
  - 403 — the role lacks permission;
  - 404 — the object does not exist or belongs to another farm;
  - 405 — attempt to change or delete an event (only correction and cancellation are allowed);
  - 429 — rate limit: 30 requests/min without sign-in, 300/min per user; sign-in is locked after `LOGIN_MAX_FAILURES` failures;
  - 503 — the farm is in maintenance mode.
- Text in responses follows the `Accept-Language` header (`ru` or `en`).

```bash
curl -k -X POST https://localhost/api/auth/login/ -H "Content-Type: application/json" -d '{"email": "admin@astra.local", "password": "testpass123"}'
```

```bash
curl -k https://localhost/api/animals/ -H "Authorization: Bearer <access>"
```

| Section | Paths | Purpose |
|---|---|---|
| Sign-in | `auth/login/`, `auth/refresh/`, `auth/logout/`, `auth/me/` | Tokens, current user |
| Reference data | `species/`, `breeds/`, `locations/`, `groups/` | Species, breeds, locations, groups |
| Herd | `animals/` (+ `{id}/history/`, `{id}/attachments/`), `identifiers/`, `attachments/` | Animals, identifiers, attachments |
| Events | `weighings/`, `transfers/`, `cullings/`, `vet-actions/` (+ `{id}/correct/`, `{id}/cancel/`; `?all=true` includes replaced records) | Records with correction and cancellation |
| Veterinary | `vet-drugs/`, `vet-schedules/` | Drugs, plans |
| VetIS | `outbox/`, `sync-logs/`, `sync-conflicts/` | Queue, log, reconciliation conflicts |
| Analytics | `analytics/herd/`, `analytics/weights/`, `analytics/events/`, `analytics/groups/` | Dashboard data |
| Cameras | `cameras/`, `camera-sessions/`, `captures/`, `recordings/`, `multi-camera-sessions/`, `point-clouds/`, `agent/…` | Cameras, capture, frames, agent |
| Counting and models | `counting-sessions/`, `uploaded-videos/`, `difficult-frames/`, `health-assessments/`, `models/`, `inference-runs/` | Counting, video, condition scoring, model registry |
| CV Lab | `cv/lab/lab-sessions/`, `cv/lab/datasets/` (+ `import/`, `extract-from-video/`, `import-difficult/`), `cv/lab/dataset-items/`, `cv/lab/annotations/`, `cv/lab/runs/` (+ `start/`, `metrics/`, `report-pdf/`), `cv/lab/live-sessions/`, `cv/lab/training-jobs/` (+ `start/`, `cancel/`, `metrics/`, `promote/`) | Datasets, annotation, runs, training |
| IoT sensors | `iot/devices/`, `iot/telemetry/` (read-only) | Devices, telemetry |
| Feed and rations | `feed-items/`, `feed-suppliers/`, `feed-warehouses/`, `feed-batches/`, `feed-movements/`, `feed-balances/`, `rations/`, `ration-lines/`, `ration-assignments/`, `feeding-records/` | Warehouse, rations, feeding |
| Finance | `cost-centers/`, `cost-categories/`, `cost-entries/`, `revenue-entries/`, `production-batches/`, `batch-animals/`, `cost-allocations/` | Costs, revenue, production cost |
| Government reporting | `country-profiles/`, `cis-export-jobs/` | Countries, exports |
| Administration | `users/`, `tenant/`, `audit-log/`, `notifications/`, `notification-rules/`, `license/` | Users, farm, audit log, notifications |
| Monitoring | `health/` (no sign-in: database, Redis, Celery, MQTT broker when `MQTT_ENABLED`), `livez/` | Health checks |
