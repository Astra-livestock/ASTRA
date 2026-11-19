<p align="center">
  <img src="docs/images/banner-en.png" alt="ASTRA — livestock record keeping" width="100%">
</p>

<p align="center">
  <a href="README.md">Русский</a> · <b>English</b>
</p>

<p align="center">
  <a href="https://github.com/andreyandreyka56-cloud/Diplom_HMS/actions/workflows/ci.yml"><img src="https://github.com/andreyandreyka56-cloud/Diplom_HMS/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/coverage-100%25-2F6B3B" alt="Test coverage 100%">
  <img src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white" alt="Python 3.12">
  <img src="https://img.shields.io/badge/Django-5.2_LTS-092E20?logo=django&logoColor=white" alt="Django 5.2 LTS">
  <img src="https://img.shields.io/badge/PostgreSQL-17-4169E1?logo=postgresql&logoColor=white" alt="PostgreSQL 17">
  <img src="https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white" alt="Docker Compose">
  <img src="https://img.shields.io/badge/WCAG-2.1_AA-5C2D91" alt="WCAG 2.1 AA accessibility">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-B8843A" alt="MIT license"></a>
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#features">Features</a> ·
  <a href="#deploying-for-a-real-farm">Installation</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#documentation">Documentation</a> ·
  <a href="#project-status">Status</a>
</p>

**ASTRA** is a web platform for livestock record keeping on a farm: sheep and goats, dairy and beef cattle, horses. It covers the whole life of an animal: arrival, identification, weighings, transfers, veterinary care, feed and costs, disposal. Reporting to the Russian state veterinary system VetIS (FGIS VetIS) and to government systems of other CIS countries goes from here too. Alongside it run cameras that count animals, a computer vision lab where models are fine-tuned on the farm's own footage, and IoT sensors.

The system runs on a single server in the farm's local network and works offline (except for the VetIS exchange). The demo stand starts with **a single command**; a real farm installation takes [five steps](#deploying-for-a-real-farm).

<p align="center">
  <img src="docs/images/en/dashboard.jpg" alt="Farm dashboard" width="100%">
</p>

## Contents

- [Who it is for](#who-it-is-for)
- [Quick start](#quick-start)
- [Features](#features)
- [Screenshots](#screenshots)
- [Requirements](#requirements)
- [Deploying for a real farm](#deploying-for-a-real-farm)
- [Operations](#operations)
- [Roles and permissions](#roles-and-permissions)
- [Architecture](#architecture)
- [Repository layout](#repository-layout)
- [REST API](#rest-api)
- [Development](#development)
- [Security](#security)
- [Project status](#project-status)
- [Limitations](#limitations)
- [FAQ](#faq)
- [Glossary](#glossary)
- [Documentation](#documentation)
- [Contributing](#contributing)
- [License](#license)

## Who it is for

| You are | What you get | Start with |
|---|---|---|
| **A farm** (owner, livestock specialist, veterinarian, accountant) | Herd records, veterinary care, feed, finance and reporting in one system on your own server | [Quick start](#quick-start), then the [user guide](docs/en/USER_GUIDE.md) |
| **A server administrator** | Docker installation, backups with point-in-time recovery, updates with automatic rollback, monitoring | [Deploying for a real farm](#deploying-for-a-real-farm), [DEPLOYMENT](docs/en/DEPLOYMENT.md), [RUNBOOK](docs/en/RUNBOOK.md) |
| **A developer** | A modular Django monolith with 100% test coverage, a REST API with 206 paths, CI with end-to-end stack checks | [Development](#development), [DEVELOPMENT](docs/en/DEVELOPMENT.md), [CONTRIBUTING](CONTRIBUTING.en.md) |
| **An integrator** | FGIS VetIS exchange through an outbox, CIS export files, MQTT for sensors, an OpenAPI schema | [REST API](#rest-api), [VetIS](docs/en/INTEGRATION_VETIS.md), [IoT sensors](mosquitto/README.en.md) |
| **A computer vision engineer** | Counting animals crossing a line, a lab with annotation, COCO metrics and YOLO fine-tuning with ONNX export | [Cameras and CV](docs/en/CV.md) |

## Quick start

You need [Docker Desktop](https://www.docker.com/products/docker-desktop/) (Windows, macOS) or Docker Engine with Compose 2.24+ (Linux), Git, and free ports 80 and 443.

```bash
git clone https://github.com/andreyandreyka56-cloud/Diplom_HMS.git && cd Diplom_HMS && docker compose up -d --build
```

The first start takes 3–5 minutes: building the image, running migrations and loading the demo farm. Then open **https://localhost**. The browser will warn about a self-signed certificate: choose "Advanced → Proceed". Sign in with any demo account. Switch the interface language with the **RU / EN** toggle in the side menu or on the sign-in page.

| Role | Email | Password |
|---|---|---|
| Administrator | `admin@astra.local` | `testpass123` |
| Owner | `owner@astra.local` | `testpass123` |
| Livestock specialist | `zootech@astra.local` | `testpass123` |
| Veterinarian | `vet@astra.local` | `testpass123` |
| Accountant | `accountant@astra.local` | `testpass123` |
| Viewer | `viewer@astra.local` | `testpass123` |

The demo farm has 30 animals of several species with weighing, transfer and veterinary history, drugs and treatment plans, a feed warehouse and rations, costs and revenue, sensors with readings, and a VetIS queue. All data is fictional.

To have the demo farm's own data in English as well (animal names, groups, feeds, notifications), start it with `DEMO_LANGUAGE=en` on the first start or after `docker compose down -v`:

```bash
DEMO_LANGUAGE=en docker compose up -d --build
```

In PowerShell: `$env:DEMO_LANGUAGE="en"; docker compose up -d --build`.

> [!WARNING]
> The demo stand is for evaluation only: everyone knows the demo password. That is why, without `.env`, the site opens on this computer only and every page shows a "Demo mode" notice. For a real farm, create `.env` from `.env.example` (it has `DEMO_DATA=false` and access from the farm network) and set passwords before the first start. See [Deploying for a real farm](#deploying-for-a-real-farm).

**Check that everything works:**

```bash
docker compose ps                                        # every service is healthy
docker compose exec web python manage.py release_check   # database, Redis, Celery and a control task
curl -k https://localhost/api/health/                    # {"status": "healthy", ...}
```

| More addresses | |
|---|---|
| Swagger UI (after sign-in) | https://localhost/api/docs/ |
| OpenAPI schema | https://localhost/api/schema/ |
| Service health | https://localhost/api/health/ |
| Mobile tag scanner | https://localhost/m/scan/ |
| Django admin site | https://localhost/admin/ |

Stop with `docker compose down` (data is kept); start from scratch with `docker compose down -v`.

## Features

| | Area | What it does |
|---|---|---|
| 🐑 | **Herd** | Animal records with parents, group, status, photo and custom fields; species and breeds, locations and groups; identifiers (ear tag, RFID, official ID, microchip) with a primary one; Excel import and export, SELEKS exchange |
| 📒 | **Record events** | Weighings, transfers, culling, veterinary actions. A record is never edited or deleted: only corrected or cancelled with a reason and author. The animal's state is recalculated along the chain of events |
| 💉 | **Veterinary** | Drugs with withdrawal periods, treatment plans, overdue reminders, herd health dashboard |
| 📊 | **Analytics** | Dashboards and weight gain charts, PDF animal card and herd report |
| 🌾 | **Feed and rations** | Warehouse with batches and expiry dates, FIFO receipts and issues, feed horizon, rations assigned to groups |
| 💰 | **Finance** | Cost centres and categories, revenue, production batches, cost allocation and unit cost |
| 🏛️ | **VetIS and CIS** | Delivery to FGIS VetIS (Herriot) via a transactional outbox with retries: nothing is lost even if VetIS is down for days. Built-in simulator; export files for state systems of RU, KZ, BY, UZ, KG |
| 📷 | **Cameras and counting** | USB, IP (RTSP), Intel RealSense, ZED 2i, video file; recording, counting animals crossing a line with double-count protection, processing of uploaded videos |
| 🧠 | **CV lab** | Datasets (YOLO, COCO, Pascal VOC), built-in annotation tool, mAP via COCOeval, PR and ROC curves; YOLO training and fine-tuning with ONNX export |
| 📡 | **IoT sensors** | MQTT broker with an account per device, immutable telemetry, replay protection |
| 📱 | **Mobile scanner** | PWA: find an animal by ear tag or RFID with the phone camera |
| 🔐 | **Security** | 8 roles with a single permission matrix, tenant isolation, audit log, JWT revocation, brute-force protection, CSP without inline scripts lacking a nonce, HTTPS |
| 💾 | **Data safety** | A daily verified dump, a weekly base backup and WAL archive for recovery to any point in time, backup encryption, an off-site copy with SHA-256 checks, reversible restore |
| 🌐 | **Two languages** | The whole interface, emails, PDFs and reference data in Russian and English, with a switch in the menu |

Features with caveats (CV accuracy without a custom model, manual submission of files to CIS state systems and more) are listed under [Limitations](#limitations).

## Screenshots

<table>
  <tr>
    <td width="50%"><img src="docs/images/en/animal-card.jpg" alt="Animal record"><p align="center"><sub>Animal record: event and correction history</sub></p></td>
    <td width="50%"><img src="docs/images/en/analytics.jpg" alt="Analytics"><p align="center"><sub>Analytics: herd structure and average weight by species</sub></p></td>
  </tr>
  <tr>
    <td><img src="docs/images/en/herd-health.jpg" alt="Herd health"><p align="center"><sub>Herd health dashboard</sub></p></td>
    <td><img src="docs/images/en/feed.jpg" alt="Feed warehouse"><p align="center"><sub>Feed warehouse and feed horizon</sub></p></td>
  </tr>
  <tr>
    <td><img src="docs/images/en/video-result.jpg" alt="Video head count"><p align="center"><sub>Head count from video</sub></p></td>
    <td><img src="docs/images/en/vetis-sync.jpg" alt="VetIS exchange"><p align="center"><sub>VetIS exchange queue</sub></p></td>
  </tr>
</table>

<p align="center">
  <img src="docs/images/en/mobile-dashboard.jpg" alt="Dashboard on a phone" width="260">
  &nbsp;&nbsp;
  <img src="docs/images/en/mobile-scan.jpg" alt="Tag scanner" width="260">
</p>

## Requirements

**Software.** Docker Engine with Compose 2.24+ (Linux) or Docker Desktop (Windows 10/11 with WSL 2, macOS). Development also needs Python 3.12.

**Server.** An estimate based on the container memory limits in `docker-compose.yml`; check the load of a particular farm on its own hardware (`loadtests/`).

| Configuration | CPU | Memory | Disk |
|---|---|---|---|
| Records without model training (main stack) | 2 cores, 4 recommended | 4 GB, 8 GB recommended | 20 GB for images and the database + space for backups and videos |
| With model training (`training` profile) | 4+ cores | 16 GB (the training container uses up to 6 GB) | + datasets and model weights |

Default backup retention: daily dumps for 7 days, two weekly base backups and up to 30 days of WAL archive. Counting from video needs space for clips (`CV_VIDEO_RETENTION_DAYS`, 30 days by default).

**Network.** Ports 80 and 443 on the server; 1883/8883 only with IoT sensors. Internet access is needed for the VetIS exchange and for building the image, not for work in the local network. All front-end libraries are vendored; no CDN is used.

**Clients.** Current Chrome, Edge, Firefox, Safari; on a phone, a browser with camera access for the tag scanner (over HTTPS).

## Deploying for a real farm

1. **Settings.** `cp .env.example .env` (Windows: `copy .env.example .env`). Keep `DEMO_DATA=false` and `WEB_BIND=0.0.0.0`. **Before the first start**, set long random `DB_PASSWORD` and `REDIS_PASSWORD`, put the server's name or IP into `ALLOWED_HOSTS`, configure `EMAIL_*` for outgoing mail, and set `BACKUP_PASSPHRASE` if backups should be encrypted.
2. **Start.** `docker compose up -d --build`.
3. **Check the configuration.** There should be no `monitoring.W*` warnings: `docker compose exec web python manage.py check --deploy`.
4. **Farm and administrator** (the password is asked interactively): `docker compose exec web python manage.py init_farm --name "My Farm" --email admin@farm.example`.
5. **Certificate and backups.** Replace the self-signed certificate with yours in `nginx/certs/` and schedule an off-site copy of backups: `bash scripts/export_backups.sh /mnt/usb/astra-backups --with-pitr` (cron or Windows Task Scheduler).

**Optional modules** are enabled with Docker Compose profiles:

| Profile | What it adds | Command |
|---|---|---|
| `iot` | MQTT broker and telemetry ingestion | `docker compose --profile iot up -d` |
| `training` | Container for model training and fine-tuning | `docker compose --profile training up -d --build celery-trainer` |
| `storage` | SeaweedFS S3 storage for files | `docker compose --profile storage up -d` |

The full guide (every `.env` setting, phone access in the local network, profiles, troubleshooting) is in [docs/en/DEPLOYMENT.md](docs/en/DEPLOYMENT.md).

## Operations

| Task | How | Details |
|---|---|---|
| **Update** | `bash scripts/deploy.sh` (to `origin/main` with green CI) or `bash scripts/deploy.sh v2.2.0`. A safety copy is made first. The version is accepted only after `release_check` passes; a failed build, start or check rolls back automatically | [RUNBOOK §9](docs/en/RUNBOOK.md#9-update-and-rollback) |
| **Backup now** | `docker compose exec web python manage.py backup_now` | [RUNBOOK §1](docs/en/RUNBOOK.md#1-daily-backups) |
| **Restore from a dump** | `docker compose exec web bash scripts/restore.sh /backups/farmdb_….dump --with-media /backups/media_….tar.gz`. The dump is restored into a separate database and checked; the previous database is kept for rollback | [RUNBOOK §1](docs/en/RUNBOOK.md#1-daily-backups) |
| **Point-in-time recovery** | `bash scripts/pitr_restore.sh base_… --target-time "2026-11-12 14:30:00+03"` | [RUNBOOK §2](docs/en/RUNBOOK.md#2-point-in-time-recovery-pitr) |
| **Off-site copy** | `bash scripts/export_backups.sh <directory> --with-pitr`: dumps, files, keys, base backup and WAL with SHA-256 checks | [RUNBOOK §1](docs/en/RUNBOOK.md#1-daily-backups) |
| **Drills** | `docker compose exec web bash scripts/dr_drill.sh` once a month (restore into a temporary database, PASS/FAIL) | [RUNBOOK §1](docs/en/RUNBOOK.md#1-daily-backups) |
| **Monitoring** | `/api/health/`; the `system_health_check` task runs every 15 minutes and notifies administrators about disk, backups, WAL, Celery, the VetIS queue and certificate expiry | [RUNBOOK](docs/en/RUNBOOK.md) |
| **Maintenance** | `docker compose exec web python manage.py set_maintenance --tenant <UUID>` (turn off with `--off`): the farm becomes read-only | [DEPLOYMENT](docs/en/DEPLOYMENT.md) |
| **Security releases** | The `Security weekly` workflow checks dependencies, images and the lag behind patch releases every Monday | [RUNBOOK §9](docs/en/RUNBOOK.md#9-update-and-rollback) |

## Roles and permissions

Permissions come from one matrix, `RBAC_MATRIX` in [`apps/accounts/permissions.py`](apps/accounts/permissions.py); the API, web pages and the menu all use it. Menu items unavailable to a role are hidden.

| Role | Main work | Can change |
|---|---|---|
| Administrator | Farm settings, users, cameras, VetIS | Everything |
| Owner | The whole farm, finance, CV lab | Everything except server monitoring and the VetIS queue |
| Livestock specialist | Herd, groups, weighings, transfers, feed, cameras and counting, sensors | Herd records, feed, rations, cameras |
| Veterinarian | Treatments, drugs, plan, herd health | Veterinary records and identifiers; herd is read-only |
| Accountant | Costs, revenue, unit cost, state system exports | Finance, feed, state reporting |
| Viewer | Viewing and report exports | Nothing |
| Support | Server diagnostics | Nothing; sign-in with a service token only |
| Temporary administrator | Vendor access to help the farm | Everything; sign-in with a service token only |

Service roles are not assigned in the interface: the server administrator issues a token with `issue_support_token` (valid for up to 72 hours, revocable, audited).

Farm data is isolated: a user sees only their own farm, and a link to another farm's object shows "Not found". Shared reference data (species, breeds, base CV models) can be changed only by the server's superuser.

## Architecture

A modular Django monolith: one codebase, several processes (web, background workers, scheduler, training worker, MQTT ingestion). One server per farm (or several farms) in the local network.

```mermaid
flowchart LR
    U[Browser, phone PWA] -->|HTTPS| N[nginx<br/>TLS, static files]
    AG[Camera agent<br/>another PC] -->|HTTPS| N
    N --> W[web<br/>Django + DRF, gunicorn]
    W --> P[(PostgreSQL 17)]
    W --> R[(Redis)]
    R --> C[celery-default<br/>PDF, import, VetIS,<br/>backups, ONNX inference]
    R --> T[celery-trainer<br/>YOLO training]
    B[celery-beat] --> R
    C --> P
    C -->|SOAP| V[FGIS VetIS]
    T -->|ONNX model| P
    D[Sensors] -->|MQTT| M[mosquitto] --> Q[mqtt-consumer] --> P
    P -->|WAL| A[(WAL archive<br/>and backups)]
```

**Services** (`docker-compose.yml`):

| Service | Purpose | Published ports | Memory limit |
|---|---|---|---|
| `nginx` | TLS, static files, maintenance page | 80, 443 | 256 MB |
| `web` | Django + DRF under gunicorn (up to 4 workers by default) | — | `WEB_MEMORY_LIMIT`, 1 GB |
| `celery-default` | Background jobs: PDF, import, VetIS, backups, inference, CV lab | — | 1.5 GB |
| `celery-beat` | Schedule: backups, VetIS retries, health checks, reminders | — | 512 MB |
| `db` | PostgreSQL 17 with WAL archiving | — | — |
| `redis` | Task broker and cache | — | — |
| `certs` | Creates a self-signed certificate once | — | — |
| `celery-trainer` | YOLO training and fine-tuning (`training` profile) | — | `TRAINER_MEMORY_LIMIT`, 6 GB |
| `mosquitto`, `mqtt-consumer` | MQTT broker and telemetry ingestion (`iot` profile) | 1883, 8883 | — |
| `seaweedfs` | S3 file storage (`storage` profile) | 127.0.0.1 only | — |

Third-party images are pinned by digest. Without `.env`, every port is published on 127.0.0.1 only.

**Key decisions**

- **Immutable events.** Records have legal weight, so a mistake is fixed by a new correction record with a reason, and the original stays in history.
- **Outbox in the same transaction as the event.** The event and the VetIS request are saved together; delivery happens in the background with retries and reconciliation.
- **Tenant isolation on three levels:** querysets, serializers and forms, and a check in the model's `save()`, for every write path. A CI test crawls every API list and page as another farm.
- **ONNX Runtime for inference, training in a separate image.** The main image stays small and free of PyTorch; trained models are exported to ONNX.
- **Closed by default.** Tests verify that every page and endpoint requires sign-in and a permission from the role matrix.
- **Reversible restore.** A dump is restored into a separate database and replaces the working one only after a check.

**Stack:**

| Layer | Technologies |
|---|---|
| Server | Python 3.12, Django 5.2 LTS, Django REST Framework, drf-spectacular, SimpleJWT, Celery, gunicorn |
| Data | PostgreSQL 17 (pg_trgm, WAL archiving), Redis 7, SeaweedFS (S3, optional) |
| Interface | Django templates, Bootstrap 5, Chart.js, PWA; CSP with a nonce, no CDN |
| Documents | WeasyPrint (PDF), openpyxl (Excel) |
| Computer vision | OpenCV, ONNX Runtime, pycocotools; PyTorch and Ultralytics YOLO in the training image only |
| Integrations | SOAP for FGIS VetIS, Eclipse Mosquitto (MQTT) |
| Infrastructure | Docker Compose, nginx, GitHub Actions |

## Repository layout

```
├── apps/                  # Django applications (one domain area per application)
│   ├── accounts/          #   farms, users, roles (RBAC), registration, audit, sign-in protection
│   ├── core/              #   animals, groups, breeds, identifiers, attachments, import/export, PWA
│   ├── events/            #   immutable events: weighings, transfers, culling
│   ├── veterinary/        #   veterinary actions, drugs, plans
│   ├── species_*/         #   species modules: sheep and goats, dairy and beef cattle, horses
│   ├── analytics/         #   dashboards, charts, PDF reports
│   ├── notifications/     #   notifications and emails
│   ├── integration/       #   VetIS: outbox, transport (SOAP and simulator), operations, reference data, reconciliation
│   ├── cis/               #   export files for CIS state systems
│   ├── cameras/           #   cameras: adapters, recording, camera agent
│   ├── cv/                #   head counting, video processing, condition scoring, model registry
│   ├── cv_lab/            #   CV lab: datasets, annotation, metrics, training
│   ├── iot/               #   IoT devices, telemetry, MQTT
│   ├── feed/, rations/    #   feed warehouse, rations
│   ├── finance/           #   costs, revenue, unit cost
│   ├── licensing/         #   plan features, support tokens
│   └── monitoring/        #   health checks, backups, server checks, release acceptance
├── config/                # settings (base / dev / prod / test), Celery, gunicorn, URLs
├── templates/, static/    # HTML templates and static files (vendored libraries in the repository)
├── locale/en/             # English interface translation (gettext)
├── scripts/               # deployment, backups, restore, drills, lock files, camera SDKs
├── docs/                  # documentation; docs/en in English
├── nginx/, postgres/, mosquitto/, seaweedfs/   # service configuration
├── loadtests/             # Locust load scenario
├── .github/workflows/     # CI, weekly security check, release
├── docker-compose.yml     # stack with the training, iot and storage profiles
├── docker-compose.dev.yml # PostgreSQL and Redis for local development
└── .env.example           # configuration template with every setting
```

Tests live next to the code in `apps/<application>/tests/`. The full layout and conventions are in [docs/en/DEVELOPMENT.md](docs/en/DEVELOPMENT.md#repository-layout).

## REST API

206 paths and 357 operations under `/api/`. Interactive documentation: Swagger at `/api/docs/` (after sign-in); the schema is at `/api/schema/` and in [docs/openapi.yaml](docs/openapi.yaml).

```bash
# sign in: an access token valid for 8 hours, a refresh token for 7 days
curl -k -X POST https://localhost/api/auth/login/ -H "Content-Type: application/json" \
     -d '{"email": "admin@astra.local", "password": "testpass123"}'

# list animals
curl -k https://localhost/api/animals/ -H "Authorization: Bearer <access>"
```

Permissions follow the same role matrix; another farm's object returns 404; events cannot be changed or deleted (405), only corrected or cancelled. Response texts use the language from `Accept-Language`. Status codes, rate limits and the endpoint map are in [docs/en/API.md](docs/en/API.md).

## Development

The application runs from a Python virtual environment, with PostgreSQL and Redis in Docker:

```bash
docker compose -f docker-compose.dev.yml up -d
python -m venv venv && source venv/bin/activate      # Windows: venv\Scripts\activate
pip install -r requirements-dev.txt
python manage.py migrate && python manage.py seed_test_data
python manage.py runserver
```

**Checks** (CI runs the same):

```bash
ruff check .                                   # style and common mistakes
mypy apps config                               # types
python manage.py makemigrations --check        # no missing migrations
pytest -q --cov=apps --cov-fail-under=100      # ~2,550 tests on PostgreSQL and Redis, 100% coverage
```

**What CI checks:** tests with 100% coverage; building and starting the whole stack as described in this README; backup, reversible restore, point-in-time recovery and an off-site copy with checksum verification; release acceptance; security headers; all 152 pages in Chromium in both languages (JavaScript errors and WCAG 2.1 AA accessibility via axe-core); Trivy, pip-audit, ShellCheck, Hadolint. Weekly: vulnerabilities and the lag behind patch releases.

**Conventions** enforced by tests:

- all interface text goes through `gettext` / `{% translate %}` with an English translation in `locale/en`;
- inline scripts only with a `nonce`; events use `data-action` attributes from the registry in `static/js/actions.js`;
- every form field has an associated label, every page has one `h1` heading;
- every query for farm data is filtered by farm;
- events are never changed or deleted, only corrected and cancelled.

Details: [docs/en/DEVELOPMENT.md](docs/en/DEVELOPMENT.md) and [CONTRIBUTING.en.md](CONTRIBUTING.en.md).

## Security

- 8 roles with a single permission matrix; tenant isolation is verified in CI by crawling every API list and page.
- JWT with revocation on sign-out, sign-in lockout after repeated failures, rate limits.
- Content Security Policy with a fresh nonce per response and no external sources; HTTPS and security headers (HSTS is enabled with `SECURE_HSTS_SECONDS`).
- An audit log of user actions; immutable record events and telemetry.
- Secrets from environment variables or `*_FILE` files (Docker secrets); AES-256 backup encryption.
- Dependencies with hashes in lock files, images pinned by digest, a weekly vulnerability check.

The threat model and accepted risks are in [docs/en/SECURITY.md](docs/en/SECURITY.md). Report vulnerabilities as described in [SECURITY.en.md](SECURITY.en.md), not through public issues.

## Project status

The current version is **2.2.0**; changes since then are in the `Unreleased` section of the [changelog](CHANGELOG.en.md).

| Use | Readiness |
|---|---|
| Demonstration and training | Ready |
| Internal testing on a farm | Ready |
| Pilot on a single farm | Ready under conditions: installation per [DEPLOYMENT](docs/en/DEPLOYMENT.md) with a `.env` file, an off-site backup copy, VetIS exchange done manually or after acceptance on the test environment |
| Roll-out and production use | After acceptance of the VetIS exchange on the T2 environment, a field check of CV accuracy and recovery drills on the farm's server |

Verified automatically: features and permissions by tests; installation, backups, restore and updates in CI on a clean stack; the interface in a browser in both languages. Needs on-site verification: the exchange with the real VetIS, camera accuracy on a particular farm's animals, performance on the target hardware (the Locust measurement was taken on a developer machine: read p95 up to 56 ms with 60 users).

## Limitations

- **Computer vision accuracy depends on the farm's data.** Without a custom model, counting and body condition scoring run on heuristics, which only demonstrates the interface. Real accuracy needs annotated footage from the farm and fine-tuning ([docs/en/CV.md](docs/en/CV.md)). A person confirms the count.
- **Training runs on CPU.** Fine-tuning a small model takes minutes to hours; a GPU build is not part of the release.
- **Live camera recording** ends with the "Partial" status if the web server process restarts during the recording; for long shoots, uploading a finished clip is more reliable.
- **Species-specific events** (lambing, shearing, milk yield, shoeing, etc.) are managed via the API and the admin site, without dedicated pages.
- **CIS state systems other than VetIS** receive data as a file the operator submits manually.
- **Cerberus reference data** on the VetIS test and production environments needs tuning against real responses ([docs/en/INTEGRATION_VETIS.md](docs/en/INTEGRATION_VETIS.md)).
- **User data is not translated automatically:** species, breeds, cost categories and notifications are stored in both languages, while animal names, groups and feeds stay in the language they were entered in.

## FAQ

**Is internet access required?** Not for work in the farm network. It is needed to build the image, for the VetIS exchange and for mail through an external SMTP server.

**Can one server host several farms?** Yes: farm data is isolated and each farm has its own users. Shared species and breed reference data can be changed only by the superuser.

**How do I open the system from a phone?** Over HTTPS by the server's IP or name in the local network; the phone camera for the scanner works over HTTPS only. Setup: [DEPLOYMENT](docs/en/DEPLOYMENT.md#phone-access-in-the-local-network-tag-scanner).

**What happens if VetIS is down?** Events wait in the queue and are sent with retries once the connection is back. The queue is shown on the "VetIS exchange" page.

**How do I move the system to another server?** The off-site copy from `export_backups.sh --with-pitr` contains dumps, files, keys and `.env`; restore it on the new server as described in the [RUNBOOK](docs/en/RUNBOOK.md).

**Ports 80 and 443 are taken.** Set `HTTP_PORT` and `HTTPS_PORT` in `.env`. Other problems: [DEPLOYMENT, "Troubleshooting"](docs/en/DEPLOYMENT.md#troubleshooting).

## Glossary

| Term | Meaning |
|---|---|
| **Farm** (tenant) | An organisation with its own animals, users and settings; the unit of data isolation |
| **Record event** | A weighing, transfer, veterinary action or culling; never changed or deleted |
| **Correction, cancellation** | A new record that fixes or cancels an event, with a reason and author |
| **Outbox** | A queue of requests to external systems, saved in the same transaction as the event |
| **FGIS VetIS** | The Russian state veterinary information system (Herriot for animal records, Mercury for accompanying documents, Cerberus for reference data) |
| **T2** | The VetIS test environment used to accept an integration |
| **UNSM** | The unique number of an animal's identification device (official ID) |
| **SELEKS** | Livestock breeding software that ASTRA can exchange files with |
| **PITR** | Point-in-time recovery of the database from a base backup and the WAL archive |
| **ONNX** | A portable model format used for camera inference |

## Documentation

Every document is available in English and Russian (the switch is at the top of each page).

| Document | Contents |
|---|---|
| [User guide](docs/en/USER_GUIDE.md) | Roles and day-to-day work |
| [Deployment and operations](docs/en/DEPLOYMENT.md) | `.env` settings, installation, commands, backups, troubleshooting |
| [Runbook](docs/en/RUNBOOK.md) | Backups, point-in-time recovery, incidents, update and rollback, security releases |
| [REST API](docs/en/API.md) | Authentication, status codes, endpoint map; schema in [openapi.yaml](docs/openapi.yaml) |
| [Data model](docs/en/DATA_MODEL.md) | Applications and ER diagrams |
| [Cameras and computer vision](docs/en/CV.md) | Cameras, recording, counting, lab, model training and fine-tuning |
| [VetIS integration](docs/en/INTEGRATION_VETIS.md) | Protocol, configuration, T2 and production checklists, simulator |
| [IoT sensors](mosquitto/README.en.md) | MQTT broker, connecting devices, TLS |
| [Threat model](docs/en/SECURITY.md) | What is protected, trust boundaries, accepted risks |
| [Development](docs/en/DEVELOPMENT.md) | Local environment, tests, CI, repository layout |
| [Contributing](CONTRIBUTING.en.md) | Workflow, requirements for changes, releasing a version |
| [Changelog](CHANGELOG.en.md) | Version history and upgrade steps |

## Contributing

Suggestions and fixes are welcome: see [CONTRIBUTING.en.md](CONTRIBUTING.en.md) for the workflow and requirements. Run the [checks](#development) before a pull request, and add new interface and documentation text in both languages at once.

## License

The code is released under the [MIT](LICENSE) license. The `trainer` image used for model training includes Ultralytics YOLO, licensed under AGPL-3.0; the main application image contains no Ultralytics code. Details are in [docs/en/CV.md](docs/en/CV.md#5-licenses).

If this project helps your work or studies, you can cite it using [CITATION.cff](CITATION.cff).
