**Русский** | [English](en/API.md)

# REST API

## Карта API

206 путей, 357 операций, база `/api/`. Интерактивно — Swagger **`/api/docs/`** (после входа), схема — `/api/schema/` и файл [docs/openapi.yaml](openapi.yaml).

**Общие правила:**

- Вход: `POST /api/auth/login/` с `{"email", "password"}` → `access` (8 ч) и `refresh` (7 дней); дальше заголовок `Authorization: Bearer <access>`. Выход `POST /api/auth/logout/` отзывает и refresh, и текущий access.
- Права — по матрице ролей: `read` для GET, `write` для изменений; служебные роли — только с токеном отдельного ключа.
- Ошибки: `{"detail": "..."}` или `{"поле": ["..."]}`. Коды:
  - 400 — ошибка данных (в том числе неверный UUID в фильтре);
  - 401 — нет или отозван токен;
  - 403 — недостаточно прав роли;
  - 404 — объект не найден или принадлежит другому хозяйству;
  - 405 — изменение или удаление события (только коррекция и отмена);
  - 429 — лимит: 30 запросов/мин без входа, 300/мин на пользователя; блокировка входа после `LOGIN_MAX_FAILURES` неудач;
  - 503 — хозяйство в режиме обслуживания.
- Тексты в ответах — на языке из заголовка `Accept-Language` (`ru` или `en`).

```bash
curl -k -X POST https://localhost/api/auth/login/ -H "Content-Type: application/json" -d '{"email": "admin@astra.local", "password": "testpass123"}'
```

```bash
curl -k https://localhost/api/animals/ -H "Authorization: Bearer <access>"
```

| Раздел | Пути | Назначение |
|---|---|---|
| Вход | `auth/login/`, `auth/refresh/`, `auth/logout/`, `auth/me/` | Токены, текущий пользователь |
| Справочники | `species/`, `breeds/`, `locations/`, `groups/` | Виды, породы, локации, группы |
| Поголовье | `animals/` (+ `{id}/history/`, `{id}/attachments/`), `identifiers/`, `attachments/` | Животные, идентификаторы, вложения |
| События | `weighings/`, `transfers/`, `cullings/`, `vet-actions/` (+ `{id}/correct/`, `{id}/cancel/`; `?all=true` — с заменёнными) | Учёт с коррекцией и отменой |
| Ветеринария | `vet-drugs/`, `vet-schedules/` | Препараты, планы |
| ВетИС | `outbox/`, `sync-logs/`, `sync-conflicts/` | Очередь, журнал, конфликты сверки |
| Аналитика | `analytics/herd/`, `analytics/weights/`, `analytics/events/`, `analytics/groups/` | Данные дашбордов |
| Камеры | `cameras/`, `camera-sessions/`, `captures/`, `recordings/`, `multi-camera-sessions/`, `point-clouds/`, `agent/…` | Камеры, съёмка, кадры, агент |
| Подсчёт и модели | `counting-sessions/`, `uploaded-videos/`, `difficult-frames/`, `health-assessments/`, `models/`, `inference-runs/` | Подсчёт, видео, оценка состояния, реестр моделей |
| Лаборатория CV | `cv/lab/lab-sessions/`, `cv/lab/datasets/` (+ `import/`, `extract-from-video/`, `import-difficult/`), `cv/lab/dataset-items/`, `cv/lab/annotations/`, `cv/lab/runs/` (+ `start/`, `metrics/`, `report-pdf/`), `cv/lab/live-sessions/`, `cv/lab/training-jobs/` (+ `start/`, `cancel/`, `metrics/`, `promote/`) | Датасеты, разметка, прогоны, обучение |
| Датчики IoT | `iot/devices/`, `iot/telemetry/` (только чтение) | Устройства, телеметрия |
| Корма и рационы | `feed-items/`, `feed-suppliers/`, `feed-warehouses/`, `feed-batches/`, `feed-movements/`, `feed-balances/`, `rations/`, `ration-lines/`, `ration-assignments/`, `feeding-records/` | Склад, рационы, кормление |
| Финансы | `cost-centers/`, `cost-categories/`, `cost-entries/`, `revenue-entries/`, `production-batches/`, `batch-animals/`, `cost-allocations/` | Затраты, доходы, себестоимость |
| Госотчётность | `country-profiles/`, `cis-export-jobs/` | Страны, выгрузки |
| Администрирование | `users/`, `tenant/`, `audit-log/`, `notifications/`, `notification-rules/`, `license/` | Пользователи, хозяйство, журнал, уведомления |
| Мониторинг | `health/` (без входа: БД, Redis, Celery, брокер MQTT при `MQTT_ENABLED`), `livez/` | Проверка состояния |
