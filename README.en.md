<p align="center">
  <img src="docs/images/banner-en.png" alt="ASTRA — livestock record keeping" width="100%">
</p>

<p align="center">
  <a href="README.md">Русский</a> · <b>English</b>
</p>

<p align="center">
  <a href="https://github.com/Astra-livestock/ASTRA/actions/workflows/ci.yml"><img src="https://github.com/Astra-livestock/ASTRA/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/coverage-100%25-2F6B3B" alt="Test coverage 100%">
  <img src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white" alt="Python 3.12">
  <img src="https://img.shields.io/badge/Django-5.2_LTS-092E20?logo=django&logoColor=white" alt="Django 5.2 LTS">
  <img src="https://img.shields.io/badge/PostgreSQL-17-4169E1?logo=postgresql&logoColor=white" alt="PostgreSQL 17">
  <img src="https://img.shields.io/badge/WCAG-2.1_AA-5C2D91" alt="Accessibility WCAG 2.1 AA">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-B8843A" alt="MIT license"></a>
</p>

**ASTRA** is a livestock record-keeping system for one or more farms. It supports sheep and goats, dairy and beef cattle, and horses.

The system keeps the full history of each animal:

- arrival and identification;
- weighings and transfers;
- veterinary actions;
- feed and costs;
- disposal.

It also produces reports for the Russian state veterinary information system (FGIS VetIS) and export files for government systems of other CIS countries. Additional modules:

- camera-based headcount with a mandatory human review of the result;
- a computer vision lab for fine-tuning and reproducible evaluation of models;
- sensor telemetry over MQTT.

The system runs with Docker Compose on a server in the farm's local network. No internet connection is needed for operation; it is required only for the VetIS exchange, external mail and building images.

<p align="center">
  <img src="docs/images/en/dashboard.jpg" alt="Farm dashboard" width="100%">
</p>

## Key facts

| Item | Value |
|---|---|
| Version | 2.2.0 ([changelog](CHANGELOG.en.md)) |
| License | MIT; the `trainer` training image includes Ultralytics YOLO under AGPL-3.0 ([details](#license)) |
| Architecture | Modular Django monolith; web, Celery, beat and MQTT ingestion processes |
| Stack | Python 3.12, Django 5.2 LTS, DRF 3.18, Celery 5.7, PostgreSQL 17, Redis 7, nginx 1.30 |
| Computer vision | ONNX Runtime 1.22 on the CPU, OpenCV; training uses PyTorch and Ultralytics in a separate image |
| Deployment | Docker Compose with the `iot`, `training` and `storage` profiles; images pinned by digest |
| Languages | Interface, emails, PDFs and reference data in Russian and English; switcher in the menu |
| API | REST, 214 paths and 365 operations, OpenAPI 3 ([docs/openapi.yaml](docs/openapi.yaml)) |
| Tests | About 2,700 tests on PostgreSQL and Redis, 100% line coverage (enforced in CI) |
| CI checks | Stack started as described in this README; backup and restore; 164 pages in Chromium in both languages (JavaScript errors, axe-core); Trivy, pip-audit |

## Contents

- [Audience](#audience)
- [Quick start](#quick-start)
- [Features](#features)
- [Camera counting and result review](#camera-counting-and-result-review)
- [Screenshots](#screenshots)
- [Requirements](#requirements)
- [Installation for a farm](#installation-for-a-farm)
- [Configuration](#configuration)
- [Operations](#operations)
- [Roles and permissions](#roles-and-permissions)
- [Architecture](#architecture)
- [Data invariants](#data-invariants)
- [Repository layout](#repository-layout)
- [REST API](#rest-api)
- [Development](#development)
- [Command reference](#command-reference)
- [Security](#security)
- [Project status and limitations](#project-status-and-limitations)
- [FAQ](#faq)
- [Glossary](#glossary)
- [Documentation](#documentation)
- [Contributing](#contributing)
- [Citation](#citation)
- [License](#license)

## Audience

| Reader | Tasks | Documents |
|---|---|---|
| Farm staff: owner, zootechnician, veterinarian, accountant | Herd records, veterinary care, feed, finance, reporting | [Quick start](#quick-start), [user guide](docs/en/USER_GUIDE.md) |
| Server administrator | Installation, updates with rollback, backups and point-in-time recovery, monitoring | [Installation](#installation-for-a-farm), [DEPLOYMENT](docs/en/DEPLOYMENT.md), [RUNBOOK](docs/en/RUNBOOK.md) |
| Developer | Local environment, conventions, tests, CI | [Development](#development), [DEVELOPMENT](docs/en/DEVELOPMENT.md), [CONTRIBUTING](CONTRIBUTING.en.md) |
| Integrator | REST API, VetIS exchange, CIS exports, MQTT | [REST API](#rest-api), [API](docs/en/API.md), [VetIS](docs/en/INTEGRATION_VETIS.md), [MQTT](mosquitto/README.en.md) |
| Computer vision specialist | Passage counting, datasets, training, model evaluation | [CV](docs/en/CV.md), [datasets](docs/en/DATASETS.md) |

## Quick start

You need Docker Engine with Compose 2.24+ (Linux) or Docker Desktop (Windows 10/11 with WSL 2, macOS), Git, and free ports 80 and 443.

```bash
git clone https://github.com/Astra-livestock/ASTRA.git
cd ASTRA
docker compose up -d --build
```

The first start takes 3–5 minutes: image build, migrations and demo farm loading. Then:

1. Open `https://localhost`.
2. The browser warns about the self-signed certificate: confirm that you want to proceed.
3. Sign in with one of the demo accounts from the table below.

The **RU / EN** button in the side menu and on the sign-in page switches the interface language.

| Role | Email | Password |
|---|---|---|
| Administrator | `admin@astra.local` | `testpass123` |
| Owner | `owner@astra.local` | `testpass123` |
| Zootechnician | `zootech@astra.local` | `testpass123` |
| Veterinarian | `vet@astra.local` | `testpass123` |
| Accountant | `accountant@astra.local` | `testpass123` |
| Viewer | `viewer@astra.local` | `testpass123` |

The demo farm contains fictitious data:

- 30 animals of different species with weighing, transfer and veterinary history;
- drugs and treatment plans;
- a feed store and rations;
- costs and revenue;
- sensors with readings;
- counting sessions in every review state;
- a VetIS queue.

To get the demo data itself (names, groups, feed, notifications) in English, set `DEMO_LANGUAGE=en` on the first start or after `docker compose down -v`:

```bash
DEMO_LANGUAGE=en docker compose up -d --build
```

In PowerShell: `$env:DEMO_LANGUAGE="en"; docker compose up -d --build`.

> [!WARNING]
> The demo stack is only for evaluation: the demo password is public. Without a `.env` file, all ports are therefore published on 127.0.0.1 only, and every page shows a "Demo mode" banner. For a real farm, follow [Installation for a farm](#installation-for-a-farm).

Health check:

```bash
docker compose ps                                         # all services healthy
docker compose exec web python manage.py release_check    # database, Redis, Celery and a test task
curl -k https://localhost/api/health/                     # {"status": "healthy", ...}
```

| URL | Purpose |
|---|---|
| `https://localhost/api/docs/` | Swagger UI (after sign-in) |
| `https://localhost/api/schema/` | OpenAPI schema |
| `https://localhost/api/health/` | Service status |
| `https://localhost/m/scan/` | Mobile tag scanner (PWA) |
| `https://localhost/admin/` | Django admin |

Stop and keep the data: `docker compose down`. Full reset: `docker compose down -v` (removes the database, files, backups and keys).

## Features

| Area | Application | Functions |
|---|---|---|
| Herd | `apps/core`, `apps/species_*` | Animal records with parents, group, status, photos and custom fields. Species, breeds, locations and groups. Identifiers (ear tag, RFID, national tag number, microchip) with a primary flag. Excel import and export, file exchange with SELEX. |
| Record events | `apps/events` | Weighings, transfers, culling. Records are never edited or deleted: a correction or cancellation carries a reason and an author. Animal state is computed from the event chain. |
| Veterinary care | `apps/veterinary` | Drugs with withdrawal periods, treatment plans, overdue reminders, herd health dashboard. |
| Analytics | `apps/analytics` | Dashboards and weight-gain charts; group occupancy with the camera reconciliation. Animal PDF card and herd report. |
| Feed and rations | `apps/feed`, `apps/rations` | Store with batches and expiry dates, FIFO receipt and issue, feeding horizon, rations assigned to groups. |
| Finance | `apps/finance` | Cost centres and items, revenue, product batches, cost allocation, unit cost. |
| VetIS and CIS | `apps/integration`, `apps/cis` | Sending to FGIS VetIS (Herriot) through an outbox with retries, result polling and conflict records; a built-in simulator. Export files for RU, KZ, BY, UZ, KG. |
| Cameras | `apps/cameras` | USB, IP (RTSP), Intel RealSense, ZED 2i, video file; recording; a camera agent on a separate computer. |
| Headcount | `apps/cv` | Passage counting across a line, polygon or gate; processing of uploaded videos. Mandatory result review, reconciliation with the herd register, review quality indicators ([details](#camera-counting-and-result-review)). |
| CV lab | `apps/cv_lab` | Datasets (YOLO, COCO, Pascal VOC, MOT, video with per-frame COCO annotation), built-in annotation. mAP (COCOeval), PR and ROC curves, per-frame counting. YOLO training and fine-tuning with ONNX export. Model comparison, evaluation evidence export. |
| IoT sensors | `apps/iot` | MQTT broker with one account per device, immutable telemetry, replay protection. |
| Notifications | `apps/notifications` | In-app and email notifications: overdue treatments, count discrepancies with the register, server status. |
| Monitoring | `apps/monitoring` | Health checks, backups, release acceptance, disk, WAL, Celery, VetIS queue and certificate expiry checks. |
| Access | `apps/accounts`, `apps/licensing` | 8 roles with a single permission matrix, farm isolation, action log, support tokens. |

Feature limitations are listed in [Project status and limitations](#project-status-and-limitations).

## Camera counting and result review

A camera count is a model estimate. It enters the herd records only after a staff member decides on it. This rule is enforced in the data model and the API, not only in the interface.

```mermaid
stateDiagram-v2
    [*] --> draft
    draft --> running: processing started
    running --> awaiting_review: processing finished
    awaiting_review --> completed: confirm unchanged / correct
    awaiting_review --> cancelled: reject
    completed --> completed: further correction (new log entry)
```

1. **Pipeline** (`apps/cv/pipelines/counting.py`) runs in four steps:
   1. Detection by an ONNX model with a confidence threshold of 0.25 and the model's class filter.
   2. Greedy IoU tracker: threshold 0.3, a track is dropped after 5 missed frames.
   3. Crossing of a directed line, polygon or gate.
   4. Double-count protection: a crossing counts only if the track has been observed in at least 3 processed frames; a repeated crossing by the same track is not counted within 15 + 3 source-video frames (about 2 s at 9 fps).

   The tracker has no motion model: process video at no less than about 9 frames per second (the default frame step of 3 assumes a 25–30 fps source).

   All parameters used, the model version and the crossing events are stored with the session. Each event has a frame number and a time in the video; on the session page the time opens the video at that moment.
2. **Review gate.** While a session is `awaiting_review`, its confirmed values are `null`. It can be completed by one of three actions:
   - confirm unchanged;
   - correct, with a reason;
   - reject.

   Each decision is an immutable correction-log entry and an action-log entry. Status and count values cannot be changed through the general `PATCH`. The farm setting "Camera counts are reviewed by another employee" (off by default) prevents an operator from reviewing their own count.

   If the share of low-confidence candidate boxes reaches 15% (default), the reviewer sees a "Possible undercount" warning. This exploratory cue can miss undercounted sessions and generate false warnings; it is not a validated undercount predictor.
3. **Reconciliation with the register.** If a session has a target group and the purpose "full group recount", the confirmed count is compared with the group's headcount in the register at the time of recording (reconstructed from the record history), and a snapshot of the register is stored. The snapshot uses the record history available at the recording time (or upload time if recording time is unknown). Late-entered, backdated events are not automatically included and require explicit review. A session that moves part of a group is not reconciled with the headcount: its result is compared with the expected number, if one is given.
   - On a discrepancy, the owner, administrator and zootechnician are notified.
   - The register is never changed automatically. A discrepancy is closed by linking transfer or exit events, or by recording a counting error or an accepted difference.
4. **Review quality** (`/review-quality/`, CSV export) shows, by model and detector kind:
   - time waiting for review;
   - shares of confirmed, corrected and rejected counts;
   - size and reasons of corrections;
   - share of discrepancies with the register.
5. **Model evaluation.** The `cv_evaluate` command runs one or more models on an annotated dataset and writes a ZIP of evidence:
   - a manifest: weights SHA-256, dataset fingerprint, parameters, software versions and hardware;
   - per-frame and summary metrics;
   - a paired model comparison.

Evaluation on open data (ICAERUS sheep-passage videos and AUTH-Sheep frames, CC BY 4.0; CPU inference):

- fine-tuned YOLO11n in leave-one-video-out validation over four videos: per-frame count error (MAE) 1.45 ± 0.31 sheep; across four held-out clips (160 reference crossings), the sum of absolute differences between predicted and reference passage totals was 1 at the full source frame rate. This agreement of totals does not establish event-level crossing accuracy;
- 15 models of five YOLO generations (v5u, v8, v10, 11, 26; sizes n, s, m) under one protocol: MAE 1.30–2.39 — these results do not establish general superiority of a model generation;
- on other farms, on goats and on AUTH-Sheep pasture frames, all models undercounted.

Without annotated data from the farm itself, a camera count should therefore be treated as provisional. The experiment procedure and results are in [docs/en/CV.md, section 4](docs/en/CV.md), data sources in [docs/en/DATASETS.md](docs/en/DATASETS.md), and the raw materials S1–S9 are described in [supplementary/](supplementary/README.en.md).

## Screenshots

<table>
  <tr>
    <td width="50%"><img src="docs/images/en/animal-card.jpg" alt="Animal card"><p align="center"><sub>Animal card: event and correction history</sub></p></td>
    <td width="50%"><img src="docs/images/en/analytics.jpg" alt="Analytics"><p align="center"><sub>Analytics: herd composition and average weight by species</sub></p></td>
  </tr>
  <tr>
    <td><img src="docs/images/en/herd-health.jpg" alt="Herd health"><p align="center"><sub>Herd health dashboard</sub></p></td>
    <td><img src="docs/images/en/feed.jpg" alt="Feed store"><p align="center"><sub>Feed store and feeding horizon</sub></p></td>
  </tr>
  <tr>
    <td><img src="docs/images/en/video-result.jpg" alt="Video counting"><p align="center"><sub>Headcount from a video</sub></p></td>
    <td><img src="docs/images/en/vetis-sync.jpg" alt="VetIS exchange"><p align="center"><sub>VetIS exchange queue</sub></p></td>
  </tr>
</table>

<p align="center">
  <img src="docs/images/en/mobile-dashboard.jpg" alt="Dashboard on a phone" width="260">
  &nbsp;&nbsp;
  <img src="docs/images/en/mobile-scan.jpg" alt="Tag scanner" width="260">
</p>

## Requirements

**Software.** Docker Engine with Compose 2.24+ (Linux) or Docker Desktop (Windows 10/11 with WSL 2, macOS). Development also requires Python 3.12.

**Server.** The estimate below follows the container memory limits in `docker-compose.yml`. Check the load of a particular farm on the target hardware with the scenario in `loadtests/`.

| Configuration | CPU | Memory | Disk |
|---|---|---|---|
| Main stack (records, counting, inference) | 2 cores, 4 recommended | 4 GB, 8 GB recommended | 20 GB for images and the database, plus backups and videos |
| With model training (`training` profile) | 4 cores or more | 16 GB (training container up to 6 GB) | Plus datasets and weights |

Default backups:

- daily dumps for 7 days;
- two weekly base backups;
- a WAL archive for up to 30 days.

Counting videos are kept for `CV_VIDEO_RETENTION_DAYS` days (30 by default).

**Network.**

- Ports 80 and 443 on the server; 1883 and 8883 only when sensors are used.
- No external CDNs are used: all interface libraries are stored in the repository.

**Clients.** Current Chrome, Edge, Firefox or Safari. The tag scanner on a phone needs a browser with camera access and an HTTPS connection.

## Installation for a farm

1. **Settings.** Copy the template: `cp .env.example .env` (Windows: `copy .env.example .env`).
   - Keep `DEMO_DATA=false` and `WEB_BIND=0.0.0.0`.
   - **Before the first start**, set long random `DB_PASSWORD` and `REDIS_PASSWORD`.
   - Add the server name or IP address to `ALLOWED_HOSTS`.
   - Configure `EMAIL_*` for outgoing mail.
   - Set `BACKUP_PASSPHRASE` if backups must be encrypted.
2. **Start.** `docker compose up -d --build`.
3. **Configuration check.** Run `docker compose exec web python manage.py check --deploy`: there must be no `monitoring.W*` warnings.
4. **Farm and administrator.** `docker compose exec web python manage.py init_farm --name "Green Farm" --email admin@farm.example` — the password is asked interactively.
5. **Certificate and off-site copies.**
   - Replace the self-signed certificate with your own in `nginx/certs/`.
   - Schedule copying of backups to another medium (cron or Windows Task Scheduler): `bash scripts/export_backups.sh /mnt/usb/astra-backups --with-pitr`.

Additional modules are enabled with Docker Compose profiles:

| Profile | Adds | Command |
|---|---|---|
| `iot` | MQTT broker and telemetry ingestion | `docker compose --profile iot up -d` |
| `training` | Model training and fine-tuning container | `docker compose --profile training up -d --build celery-trainer` |
| `storage` | SeaweedFS S3 file storage | `docker compose --profile storage up -d` |

All `.env` parameters, phone access in the local network and troubleshooting are described in [docs/en/DEPLOYMENT.md](docs/en/DEPLOYMENT.md).

## Configuration

Parameters are set in `.env`: the commented template is [.env.example](.env.example), the full description is [docs/en/DEPLOYMENT.md](docs/en/DEPLOYMENT.md). The main parameters are listed below. Secrets can be passed as files through `*_FILE` variables (Docker secrets).

| Parameter | Purpose |
|---|---|
| `DEMO_DATA` | Load the demo farm on start (`true` without `.env`, `false` in the template) |
| `WEB_BIND` | Address for published ports: `127.0.0.1` (server only) or `0.0.0.0` (farm network) |
| `ALLOWED_HOSTS` | Names and addresses the system answers on |
| `DB_PASSWORD`, `REDIS_PASSWORD` | PostgreSQL and Redis passwords; set before the first start |
| `EMAIL_*` | SMTP for outgoing mail |
| `BACKUP_PASSPHRASE` | Backup encryption key (AES-256) |
| `HTTP_PORT`, `HTTPS_PORT` | External nginx ports |
| `SECURE_HSTS_SECONDS` | Enables HSTS once a trusted certificate is installed |
| `GUNICORN_WORKERS`, `WEB_MEMORY_LIMIT` | Number of web workers (up to 4 by default) and memory limit |
| `TRAINER_MEMORY_LIMIT` | Memory limit of the training container |
| `CV_VIDEO_RETENTION_DAYS` | Retention of counting videos |

VetIS and computer vision parameters are described in [INTEGRATION_VETIS](docs/en/INTEGRATION_VETIS.md) and [CV, section 6](docs/en/CV.md).

## Operations

| Task | Command | Details |
|---|---|---|
| Update | `bash scripts/deploy.sh` (to `origin/main` with passing CI) or `bash scripts/deploy.sh v2.2.0`. A safety backup is taken first; the version is accepted after `release_check`, and any failure triggers an automatic rollback | [RUNBOOK §9](docs/en/RUNBOOK.md#9-update-and-rollback) |
| Backup | `docker compose exec web python manage.py backup_now` | [RUNBOOK §1](docs/en/RUNBOOK.md#1-daily-backups) |
| Restore from a dump | `docker compose exec web bash scripts/restore.sh /backups/farmdb_….dump --with-media /backups/media_….tar.gz`. The dump is restored into a separate database and checked; the previous database is kept for rollback | [RUNBOOK §1](docs/en/RUNBOOK.md#1-daily-backups) |
| Point-in-time recovery | `bash scripts/pitr_restore.sh base_… --target-time "2026-11-12 14:30:00+03"` | [RUNBOOK §2](docs/en/RUNBOOK.md#2-point-in-time-recovery-pitr) |
| Off-site copy | `bash scripts/export_backups.sh <directory> --with-pitr`: dumps, files, keys, base backup and WAL with SHA-256 verification | [RUNBOOK §1](docs/en/RUNBOOK.md#1-daily-backups) |
| Recovery drill | `docker compose exec web bash scripts/dr_drill.sh` monthly: restore into a temporary database, PASS or FAIL result | [RUNBOOK §1](docs/en/RUNBOOK.md#1-daily-backups) |
| Monitoring | `/api/health/`; the `system_health_check` task runs every 15 minutes and notifies administrators about disk, backups, WAL, Celery, the VetIS queue and certificate expiry | [RUNBOOK](docs/en/RUNBOOK.md) |
| Maintenance mode | `docker compose exec web python manage.py set_maintenance --tenant <UUID>` (`--off` to disable): the farm becomes read-only | [DEPLOYMENT](docs/en/DEPLOYMENT.md) |
| Security updates | The `Security weekly` workflow checks dependencies, images and lag behind patch releases every Monday | [RUNBOOK §9](docs/en/RUNBOOK.md#9-update-and-rollback) |

## Roles and permissions

Permissions are defined by the single `RBAC_MATRIX` in [`apps/accounts/permissions.py`](apps/accounts/permissions.py). The API, web pages and menu all use it; menu items a role cannot access are hidden.

| Role | Main work | May change |
|---|---|---|
| Administrator | Farm settings, users, cameras, VetIS | Everything |
| Owner | The whole farm, finance, CV lab | Everything except server monitoring and the VetIS queue |
| Zootechnician | Herd, groups, weighings, transfers, feed, cameras and counting, sensors | Herd records, feed, rations, cameras, count review |
| Veterinarian | Treatments, drugs, plans, herd health | Veterinary records and identifiers; herd is read-only |
| Accountant | Costs, revenue, unit cost, government exports | Finance, feed, government reporting |
| Viewer | Viewing and exporting reports | Nothing |
| Support | Server diagnostics | Nothing; sign-in with a support token only |
| Temporary administrator | Vendor access to help the farm | Everything; sign-in with a support token only |

Service roles are not assigned in the interface. The server administrator issues a token with `issue_support_token`: valid for up to 72 hours, revocable, recorded in the action log.

Farm data is isolated. A user sees only their own farm; a link to another farm's object returns "Not found" (404). Shared reference data (species, breeds, base CV models) can be changed only by the server superuser.

## Architecture

A modular Django monolith: one codebase, several processes (web, background workers, scheduler, training worker, MQTT ingestion). One server serves one or more farms in the local network.

```mermaid
flowchart LR
    U[Browser, PWA] -->|HTTPS| N[nginx<br/>TLS, static files]
    AG[Camera agent<br/>another PC] -->|HTTPS| N
    N --> W[web<br/>Django + DRF, gunicorn]
    W --> P[(PostgreSQL 17)]
    W --> R[(Redis 7)]
    R --> C[celery-default<br/>PDF, import, VetIS,<br/>backups, ONNX inference]
    R --> T[celery-trainer<br/>YOLO training]
    B[celery-beat] --> R
    C --> P
    C -->|SOAP| V[FGIS VetIS]
    T -->|ONNX model| P
    D[Sensors] -->|MQTT| M[mosquitto] --> Q[mqtt-consumer] --> P
    P -->|WAL| A[(WAL archive<br/>and backups)]
```

Services (`docker-compose.yml`):

| Service | Purpose | Published ports | Memory limit |
|---|---|---|---|
| `nginx` | TLS, static files, maintenance page | 80, 443 | 256 MB |
| `web` | Django and DRF under gunicorn | — | `WEB_MEMORY_LIMIT`, 1 GB |
| `celery-default` | Background tasks: PDF, import, VetIS, backups, inference, CV lab | — | 1.5 GB |
| `celery-beat` | Schedule: backups, VetIS retries, health checks, reminders | — | 512 MB |
| `db` | PostgreSQL 17 with WAL archiving | — | — |
| `redis` | Task broker and cache | — | — |
| `certs` | One-off creation of a self-signed certificate | — | — |
| `celery-trainer` | YOLO training and fine-tuning (`training` profile) | — | `TRAINER_MEMORY_LIMIT`, 6 GB |
| `mosquitto`, `mqtt-consumer` | MQTT broker and telemetry ingestion (`iot` profile) | 1883, 8883 | — |
| `seaweedfs` | S3 file storage (`storage` profile) | 127.0.0.1 only | — |

Third-party images are pinned by digest; without `.env`, all ports are published on 127.0.0.1 only.

Design decisions:

- **Immutable events.** Records have legal weight: an error is fixed by a new correction record with a reason, and the original remains in the history.
- **Outbox in the same transaction as the event.** The event and the VetIS request are saved atomically; sending runs in the background with retries and reconciliation.
- **Farm isolation at three levels:**
  - query filtering;
  - checks in serializers and forms;
  - a check in the model's `save()`.

  A CI test walks every API list and page as another farm.
- **A camera estimate is not a record.** Only confirmation or correction creates a confirmed count; rejection does not; reconciliation with the register never changes the register.
- **ONNX Runtime for inference, a separate image for training.** The main image contains neither PyTorch nor Ultralytics; a trained model is exported to ONNX.
- **Closed by default.** Tests check that every page and endpoint requires sign-in and a permission from the role matrix.
- **Reversible restore.** A dump is restored into a separate database and replaces the working one only after a check.

Stack:

| Layer | Technologies |
|---|---|
| Server | Python 3.12, Django 5.2 LTS, Django REST Framework 3.18, drf-spectacular, SimpleJWT, Celery 5.7, gunicorn |
| Data | PostgreSQL 17 (pg_trgm, WAL archiving), Redis 7, SeaweedFS (S3, optional) |
| Interface | Django templates, Bootstrap 5, Chart.js, PWA; CSP with nonces, no CDN |
| Documents | WeasyPrint (PDF), openpyxl (Excel) |
| Computer vision | OpenCV, ONNX Runtime 1.22, pycocotools; PyTorch and Ultralytics in the training image only |
| Integrations | SOAP for FGIS VetIS, Eclipse Mosquitto (MQTT) |
| Infrastructure | Docker Compose, nginx, GitHub Actions |

The data model and ER diagrams are in [docs/en/DATA_MODEL.md](docs/en/DATA_MODEL.md).

## Data invariants

These rules are checked by tests and must be preserved by any code change.

| Invariant | Implemented in | Tests |
|---|---|---|
| Every query on farm data is filtered by farm; another farm's object returns 404 | model managers and `save()`, serializers | `apps/core/tests/test_tenant_isolation.py`, `test_cov_tenant_crawl.py` |
| Record events and telemetry are never changed or deleted (405); a fix is a correction or cancellation | `apps/events`, `apps/iot` | `apps/core/tests/test_immutability.py` |
| Confirmed count values are `null` until a reviewer decides; only review actions change the status | `apps/cv/services.py`, `apps/cv/serializers.py` | `apps/cv/tests/test_review_gate.py` |
| Reconciliation of a count with the register never changes the register; only a full group recount is reconciled with the headcount | `apps/cv/services.py` | `apps/cv/tests/test_reconciliation.py`, `test_counting_purpose.py` |
| A counting event never changes once written, including its frame and video time | `apps/cv/models.py` | `apps/cv/tests/test_event_frame.py` |
| An event and its request to an external system are saved in one transaction | `apps/integration` | `apps/integration/tests/test_outbox_state_machine.py` |
| Permissions follow `RBAC_MATRIX` for the API, pages and menu | `apps/accounts/permissions.py` | `apps/accounts/tests/test_rbac.py` |
| All interface text goes through gettext and has an English translation | templates, `locale/en` | `apps/core/tests/test_i18n.py` |

## Repository layout

```
├── apps/                  # Django applications: one domain area per application
│   ├── accounts/          #   farms, users, roles (RBAC), registration, action log, sign-in protection
│   ├── core/              #   animals, groups, breeds, identifiers, attachments, import and export, PWA
│   ├── events/            #   immutable events: weighings, transfers, culling
│   ├── veterinary/        #   veterinary actions, drugs, plans
│   ├── species_*/         #   species modules: sheep and goats, dairy and beef cattle, horses
│   ├── analytics/         #   dashboards, charts, PDF reports
│   ├── notifications/     #   notifications and emails
│   ├── integration/       #   VetIS: outbox, transport (SOAP and simulator), operations, dictionaries, reconciliation
│   ├── cis/               #   exports for government systems of CIS countries
│   ├── cameras/           #   cameras: adapters, recording, camera agent
│   ├── cv/                #   counting, review gate, register reconciliation, video processing, model registry
│   ├── cv_lab/            #   CV lab: datasets, annotation, metrics, training, evaluation
│   ├── iot/               #   devices, telemetry, MQTT
│   ├── feed/, rations/    #   feed store, rations
│   ├── finance/           #   costs, revenue, unit cost
│   ├── licensing/         #   plan features, support tokens
│   └── monitoring/        #   health checks, backups, server checks, release acceptance
├── config/                # settings (base, dev, prod, test), Celery, gunicorn, URLs
├── templates/, static/    # HTML templates and static files (third-party libraries stored in the repository)
├── locale/en/             # English interface translation (gettext)
├── scripts/               # deployment, backups, restore, drills, lock files, camera SDKs, CV experiment
├── docs/                  # documentation (Russian); docs/en — English versions
├── supplementary/         # description and checksums of the S1–S9 article materials (archives in the release)
├── nginx/, postgres/, mosquitto/, seaweedfs/   # service configuration
├── loadtests/             # Locust load scenario
├── .github/workflows/     # CI, weekly security check, release
├── docker-compose.yml     # stack with the training, iot and storage profiles
├── docker-compose.dev.yml # PostgreSQL and Redis for local development
└── .env.example           # configuration template with all parameters
```

Tests live next to the code: `apps/<application>/tests/`. The full layout and conventions are in [docs/en/DEVELOPMENT.md](docs/en/DEVELOPMENT.md#repository-layout).

## REST API

214 paths and 365 operations under `/api/`. Interactive documentation: Swagger UI at `/api/docs/` (after sign-in); the schema is at `/api/schema/` and in [docs/openapi.yaml](docs/openapi.yaml).

```bash
# Sign in: access token for 8 hours, refresh token for 7 days
curl -k -X POST https://localhost/api/auth/login/ -H "Content-Type: application/json" \
     -d '{"email": "admin@astra.local", "password": "testpass123"}'

# List animals
curl -k https://localhost/api/animals/ -H "Authorization: Bearer <access>"

# Confirm a counting session unchanged
curl -k -X POST https://localhost/api/counting-sessions/<id>/confirm/ -H "Authorization: Bearer <access>"
```

API rules:

- permissions follow the role matrix;
- another farm's object returns 404;
- events cannot be changed or deleted (405), only corrected or cancelled;
- response texts use the language from the `Accept-Language` header.

Error codes, rate limits and the endpoint map are in [docs/en/API.md](docs/en/API.md).

## Development

The application runs from a Python virtual environment; PostgreSQL and Redis run in Docker:

```bash
docker compose -f docker-compose.dev.yml up -d
python -m venv venv && source venv/bin/activate      # Windows: venv\Scripts\activate
pip install -r requirements-dev.txt
python manage.py migrate && python manage.py seed_test_data
python manage.py runserver
```

Checks before a change (CI runs the same):

```bash
ruff check .                                   # style and common errors
mypy apps config                               # types
python manage.py makemigrations --check        # no missing migrations
pytest -q --cov=apps --cov-fail-under=100      # tests on PostgreSQL and Redis, 100% coverage
```

What CI checks (`.github/workflows/ci.yml`):

- tests with 100% coverage;
- building and starting the whole stack as described in this README;
- backup, reversible restore, point-in-time recovery and an off-site copy with checksum verification;
- release acceptance and security headers;
- 164 pages in Chromium in both languages: JavaScript errors and WCAG 2.1 AA accessibility (axe-core);
- Trivy, pip-audit, ShellCheck and Hadolint.

Conventions enforced by tests:

- all interface text goes through `gettext` or `{% translate %}` with an English translation in `locale/en`;
- inline scripts only with a `nonce`; handlers are `data-action` attributes from the `static/js/actions.js` registry;
- every form field has a linked label, every page has exactly one `h1`;
- migrations and tests are added together with model changes.

Details: [docs/en/DEVELOPMENT.md](docs/en/DEVELOPMENT.md) and [CONTRIBUTING.en.md](CONTRIBUTING.en.md).

## Command reference

Management commands (`python manage.py <command>`; in the container: `docker compose exec web python manage.py <command>`):

| Command | Purpose |
|---|---|
| `init_farm` | Create a farm and its administrator |
| `seed_test_data` | Demo farm (`--language en` for English data) |
| `set_maintenance` | Farm maintenance mode (read-only) |
| `backup_now` | Immediate backup |
| `release_check` | Release acceptance: database, Redis, Celery, a test task |
| `check_heartbeat` | Freshness of the Celery scheduler and worker heartbeat (healthcheck) |
| `upload_media_to_storage` | Move files to S3 storage |
| `issue_support_token`, `revoke_token` | Issue and revoke support tokens |
| `refresh_vetis_dictionaries`, `vetis_retry` | Refresh VetIS dictionaries, retry sending |
| `mosquitto_provision`, `run_mqtt_consumer` | MQTT device accounts, telemetry ingestion |
| `camera_agent` | Camera agent on a separate computer |
| `cv_import_mot`, `cv_import_coco_video` | Import video with MOT or per-frame COCO annotation into the lab |
| `cv_evaluate` | Reproducible evaluation of models on a dataset, ZIP of evidence |
| `cv_hardware_report` | Environment snapshot: CPU, GPU, library versions (`--json` for monitoring) |

Scripts in `scripts/`:

| Script | Purpose |
|---|---|
| `deploy.sh` | Update with acceptance and automatic rollback |
| `backup.sh`, `restore.sh`, `pitr_restore.sh` | Backup, restore from a dump, point-in-time recovery |
| `export_backups.sh` | Off-site copy with SHA-256 verification |
| `dr_drill.sh`, `restore_drill.sh` | Recovery drills |
| `browser_smoke.py` | Crawl of pages in Chromium: JavaScript errors and accessibility |
| `lock-requirements.sh`, `update-image-pins.sh`, `check_release_lag.py` | Hashed lock files, image pinning, lag behind patch releases |
| `update-translations.sh` | Update translation files |
| `fetch_eval_datasets.py`, `import_icaerus_images.py` | Download of open datasets with checksum verification |
| `experiment_*.py`, `experiment_gpu.Dockerfile` | Reproduction of the CV experiments: YOLO11, leave-one-video-out, passage, latency, comparison of generations, figures ([CV §4](docs/en/CV.md)) |

## Security

- 8 roles with a single permission matrix; farm isolation is checked in CI by walking every API list and page.
- JWT revoked on sign-out, sign-in lockout after a series of failures, rate limits.
- Content Security Policy with a fresh nonce on every response and no external sources; HTTPS and security headers (HSTS via `SECURE_HSTS_SECONDS`).
- User action log; immutable record events and telemetry.
- Secrets from environment variables or `*_FILE` files; AES-256 backup encryption.
- Hashed dependencies in lock files, images pinned by digest, weekly vulnerability checks.

The threat model and accepted risks are in [docs/en/SECURITY.md](docs/en/SECURITY.md). Report vulnerabilities as described in [SECURITY.en.md](SECURITY.en.md), not through public issues.

## Project status and limitations

The current version is **2.2.0**. Changes after it are recorded in the `Unreleased` section of the [changelog](CHANGELOG.en.md).

| Use | Readiness |
|---|---|
| Demonstration and training | Ready |
| Internal testing on a farm | Ready |
| Pilot on one farm | Ready under these conditions: installation per [DEPLOYMENT](docs/en/DEPLOYMENT.md) with a `.env` file, off-site backup copies, VetIS exchange done manually or after acceptance on the test environment |
| Roll-out and production use | After VetIS exchange acceptance on the T2 environment, a field check of camera counting and recovery drills on the farm's server |

Verified automatically:

- functions and permissions, by tests;
- installation, backups, restore and update, in CI on a clean stack;
- the interface, in a browser in both languages.

Requires on-site verification:

- exchange with the real VetIS;
- camera accuracy on the animals of a particular farm;
- performance on the target hardware. A Locust run on the developer's machine gave a read p95 of up to 56 ms at 60 users.

Limitations:

- **VetIS exchange** has been tested against the simulator. Connection to the T2 test environment and to production follows the checklists in [INTEGRATION_VETIS](docs/en/INTEGRATION_VETIS.md). The Cerberus dictionaries need debugging against real responses.
- **Computer vision accuracy depends on the farm's data.** Without the farm's own model, counting and body-condition scoring run on heuristics and are labelled as demonstration results. Working accuracy requires annotated frames from the farm and fine-tuning ([docs/en/CV.md](docs/en/CV.md)).
- **Body-condition scoring** is a baseline image heuristic, not a validated model.
- **The released training image targets the CPU.** Fine-tuning a small model takes from minutes to hours. `scripts/experiment_gpu.Dockerfile` is provided for GPU training.
- **Frame rate.** The tracker has no motion model. At lower sampling rates, the tested ASTRA configuration showed larger net undercounts than the evaluated ByteTrack configuration; individual missed crossings were not matched.
- **Live camera recording** ends with the "Partial" status if the web server process restarts during recording; for long recordings, uploading a finished video is more reliable.
- **Species-specific events** (lambing, shearing, milk yields, shoeing and others) are managed through the API and the Django admin, without dedicated pages.
- **CIS government systems other than VetIS** receive data as a file that the operator submits manually.
- **User data is not translated automatically.** Species, breeds, cost items and notifications are stored in both languages; animal names, groups and feed stay in the language they were entered in.

## FAQ

**Is an internet connection required?** Not for work in the farm network. It is needed to build the image, for the VetIS exchange and for mail through an external SMTP server.

**Can one server host several farms?** Yes. Farm data is isolated, and each farm has its own users. Shared species and breed reference data can be changed only by the superuser.

**How do I open the system from a phone?** Over HTTPS, by the server's IP address or name in the local network. The phone camera for the scanner works only over HTTPS. Setup: [DEPLOYMENT](docs/en/DEPLOYMENT.md#phone-access-in-the-local-network-tag-scanner).

**What happens if VetIS is unavailable?** Events accumulate in the queue and are sent with retries once the connection is back. The queue is shown on the "VetIS exchange" page.

**Can a camera count go straight into the records?** No. A count always goes through review by a staff member: this is a data-model rule, not a setting.

**How do I move the system to another server?** The off-site copy made by `export_backups.sh --with-pitr` contains dumps, files, keys and `.env`. Restore it on the new server following the [RUNBOOK](docs/en/RUNBOOK.md).

**Ports 80 and 443 are taken.** Set `HTTP_PORT` and `HTTPS_PORT` in `.env`. Other problems: [DEPLOYMENT, "Troubleshooting"](docs/en/DEPLOYMENT.md#troubleshooting).

## Glossary

| Term | Meaning |
|---|---|
| Farm (tenant) | An organisation with its own animals, users and settings; the unit of data isolation |
| Record event | Weighing, transfer, veterinary action, culling; never changed or deleted |
| Correction, cancellation | A new record that fixes or cancels an event, with a reason and an author |
| Counting session | A camera counting run: source, zone, model, parameters, crossing events and the reviewer's decision |
| Count review | A mandatory staff decision: confirm, correct or reject a provisional count |
| Headcount reconciliation | Comparison of a confirmed count with the group's headcount in the register; the register is not changed |
| Outbox | A queue of requests to external systems, saved in one transaction with the event |
| FGIS VetIS | The Russian state veterinary information system: Herriot for animal registration, Mercury for accompanying documents, Cerberus for dictionaries |
| T2 | The VetIS test environment for exchange acceptance |
| National tag number (UNSM) | The unique number of an animal's marking device in Russia |
| SELEX | Zootechnical record software with which file exchange is supported |
| PITR | Point-in-time recovery of the database from a base backup and the WAL archive |
| ONNX | A portable model format used for inference |

## Documentation

All documents are available in Russian and English: the switcher is at the top of each page, and English versions are in [docs/en](docs/en).

| Document | Contents |
|---|---|
| [User guide](docs/en/USER_GUIDE.md) | Roles and everyday work in the system |
| [Deployment and operations](docs/en/DEPLOYMENT.md) | `.env` parameters, installation, commands, backups, troubleshooting |
| [Runbook](docs/en/RUNBOOK.md) | Backups, point-in-time recovery, incidents, update and rollback |
| [REST API](docs/en/API.md) | Authentication, response codes, endpoint map; schema in [openapi.yaml](docs/openapi.yaml) |
| [Data model](docs/en/DATA_MODEL.md) | Applications and ER diagrams |
| [Cameras and computer vision](docs/en/CV.md) | Cameras, counting algorithm, review and reconciliation, lab, training, evaluation, experiment |
| [Datasets](docs/en/DATASETS.md) | Sources, licenses and checksums of the data used for model evaluation |
| [VetIS integration](docs/en/INTEGRATION_VETIS.md) | Protocol, setup, T2 and production checklists, simulator |
| [IoT sensors](mosquitto/README.en.md) | MQTT broker, connecting devices, TLS |
| [Threat model](docs/en/SECURITY.md) | Protected assets, trust boundaries, accepted risks |
| [Development](docs/en/DEVELOPMENT.md) | Local environment, tests, CI, repository layout |
| [Contributing](CONTRIBUTING.en.md) | Workflow, change requirements, release procedure |
| [Changelog](CHANGELOG.en.md) | Version history and upgrade steps |

## Contributing

The workflow and change requirements are described in [CONTRIBUTING.en.md](CONTRIBUTING.en.md). Run the [checks](#development) before opening a pull request. New interface and documentation text is added in Russian and English at the same time.

## Citation

Citation data is in [CITATION.cff](CITATION.cff); GitHub shows it in the repository sidebar as "Cite this repository". The raw materials of the computer-vision evaluation (S1–S9) are described in [supplementary/](supplementary/README.en.md): the content of each file, checksums and links to the archives in the [supplementary-s1-s9](https://github.com/Astra-livestock/ASTRA/releases/tag/supplementary-s1-s9) release.

## License

The code is distributed under the [MIT](LICENSE) license. The `trainer` image for model training includes Ultralytics YOLO under AGPL-3.0; the main application image contains no Ultralytics code. Details: [docs/en/CV.md, section 5](docs/en/CV.md#5-licenses).
