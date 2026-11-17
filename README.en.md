<p align="center">
  <img src="docs/images/banner-en.png" alt="ASTRA — livestock management platform" width="100%">
</p>

<p align="center">
  <a href="README.md">Русский</a> · <b>English</b>
</p>

<p align="center">
  <a href="https://github.com/andreyandreyka56-cloud/Diplom_HMS/actions/workflows/ci.yml"><img src="https://github.com/andreyandreyka56-cloud/Diplom_HMS/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/coverage-100%25-2F6B3B" alt="Test coverage 100%">
  <img src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white" alt="Python 3.12">
  <img src="https://img.shields.io/badge/Django-5.2-092E20?logo=django&logoColor=white" alt="Django 5.2">
  <img src="https://img.shields.io/badge/PostgreSQL-17-4169E1?logo=postgresql&logoColor=white" alt="PostgreSQL 17">
  <img src="https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white" alt="Docker Compose">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-B8843A" alt="MIT license"></a>
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#features">Features</a> ·
  <a href="#screenshots">Screenshots</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#documentation">Documentation</a>
</p>

**ASTRA** is a web platform for livestock record keeping on a farm: sheep and goats, dairy and beef cattle, horses. It covers the whole life of an animal — arrival, identification, weighings, transfers and veterinary care, feed and costs, disposal — and reporting to the Russian state veterinary system VetIS (FGIS VetIS) and to government systems of other CIS countries. Alongside it run cameras that count animals, a computer vision lab where models are fine-tuned on the farm's own footage, and IoT sensors.

The system runs on a server in the farm's local network. The demo stand starts with **a single command**; a real farm installation takes [five steps](#deploying-for-a-real-farm).

<p align="center">
  <img src="docs/images/en/dashboard.jpg" alt="Farm dashboard" width="100%">
</p>

## Quick start

You need [Docker Desktop](https://www.docker.com/products/docker-desktop/) (Windows, macOS) or Docker Engine with Compose 2.24+ (Linux), Git, and free ports 80 and 443.

```bash
git clone https://github.com/andreyandreyka56-cloud/Diplom_HMS.git && cd Diplom_HMS && docker compose up -d --build
```

The first start takes 3–5 minutes: building the image, running migrations and loading the demo farm. Then open **https://localhost** — the browser will warn about a self-signed certificate ("Advanced → Proceed") — and sign in with any demo account. Switch the interface to English with the **RU / EN** toggle in the side menu or on the sign-in page.

| Role | Email | Password |
|---|---|---|
| Administrator | `admin@astra.local` | `testpass123` |
| Owner | `owner@astra.local` | `testpass123` |
| Livestock specialist | `zootech@astra.local` | `testpass123` |
| Veterinarian | `vet@astra.local` | `testpass123` |
| Accountant | `accountant@astra.local` | `testpass123` |
| Viewer | `viewer@astra.local` | `testpass123` |

The demo farm has 30 animals of several species with weighing, transfer and veterinary history, drugs and treatment plans, a feed warehouse and rations, costs and revenue, sensors with readings, and a VetIS queue. All data is fictional.

To have the demo farm's own data in English as well (animal names, groups, feeds, notifications), start it with `DEMO_LANGUAGE=en` — on the first start or after `docker compose down -v`:

```bash
DEMO_LANGUAGE=en docker compose up -d --build
```

In PowerShell: `$env:DEMO_LANGUAGE="en"; docker compose up -d --build`.

> [!WARNING]
> The demo stand is for evaluation only: everyone knows the demo password. That is why, without `.env`, the site opens on this computer only and every page shows a "Demo mode" notice. For a real farm, create `.env` from `.env.example` (it has `DEMO_DATA=false` and access from the farm network) and set passwords before the first start — see [Deploying for a real farm](#deploying-for-a-real-farm).

| More addresses | |
|---|---|
| Swagger UI (after sign-in) | https://localhost/api/docs/ |
| Service health | https://localhost/api/health/ |
| Mobile tag scanner | https://localhost/m/scan/ |

Stop with `docker compose down` (data is kept); start from scratch with `docker compose down -v`.

## Features

| | Area | What it does |
|---|---|---|
| 🐑 | **Herd** | Animal records with parents, group, status, photo and custom fields; species and breeds, locations and groups; identifiers (ear tag, RFID, official ID) with a primary one; Excel import and export, SELEKS exchange |
| 📒 | **Record events** | Weighings, transfers, culling, veterinary actions. A record is never edited or deleted — only corrected or cancelled with a reason and author; the animal's state is recalculated along the chain |
| 💉 | **Veterinary** | Drugs with withdrawal periods, treatment plans, overdue reminders, herd health dashboard |
| 📊 | **Analytics** | Dashboards and weight gain charts, PDF animal card and herd report |
| 🌾 | **Feed and rations** | Warehouse with batches and expiry dates, FIFO receipts and issues, feed horizon, rations assigned to groups |
| 💰 | **Finance** | Cost centres and categories, revenue, production batches, cost allocation and unit cost |
| 🏛️ | **VetIS and CIS** | Delivery to FGIS VetIS (Herriot) via a transactional outbox with retries — nothing is lost even if VetIS is down for days; built-in simulator; export files for state systems of RU, KZ, BY, UZ, KG |
| 📷 | **Cameras and counting** | USB, IP (RTSP), Intel RealSense, ZED 2i, video file; counting animals crossing a line with double-count protection; processing of uploaded videos |
| 🧠 | **CV lab** | Datasets (YOLO, COCO, Pascal VOC), built-in annotation tool, mAP via COCOeval, PR and ROC curves; YOLO training and fine-tuning with ONNX export |
| 📡 | **IoT sensors** | MQTT broker with an account per device, immutable telemetry, replay protection |
| 📱 | **Mobile scanner** | PWA: find an animal by ear tag or RFID with the phone camera |
| 🔐 | **Security** | 8 roles with a single permission matrix, tenant isolation, audit log, JWT revocation, brute-force protection, CSP without external sources or inline scripts without a nonce, HTTPS |
| 🌐 | **Two languages** | Russian and English interface with a switch in the menu |

Known limitations are listed [below](#limitations).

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

## Architecture

A modular Django monolith: one codebase, several processes — web, background workers, a training worker, MQTT ingestion. One server per farm in its local network; everything except VetIS works offline.

```mermaid
flowchart LR
    U[Browser, phone PWA] -->|HTTPS| N[nginx<br/>TLS, static files]
    AG[Camera agent<br/>another PC] -->|HTTPS| N
    N --> W[web<br/>Django + DRF]
    W --> P[(PostgreSQL 17)]
    W --> R[(Redis)]
    R --> C[celery-default<br/>PDF, import, VetIS,<br/>backups, ONNX inference]
    R --> T[celery-trainer<br/>YOLO training]
    B[celery-beat] --> R
    C --> P
    C -->|SOAP| V[FGIS VetIS]
    T -->|ONNX model| P
    D[Sensors] -->|MQTT| M[mosquitto] --> Q[mqtt-consumer] --> P
```

**Key decisions**

- **Immutable events.** Records have legal weight, so a mistake is fixed by a new correction record with a reason, and the original stays in history.
- **Outbox in the same transaction as the event.** The event and the VetIS request are saved together; delivery happens in the background with retries.
- **Tenant isolation on three levels:** querysets, serializers and forms, and a check in the model's `save()` — for every write path.
- **ONNX Runtime for inference, training in a separate image.** The main image stays small and free of PyTorch; trained models are exported to ONNX.
- **Closed by default.** Tests verify that every page and endpoint requires sign-in and a permission from the role matrix.

**Stack:** Python 3.12, Django 5.2, Django REST Framework, PostgreSQL 17, Redis, Celery, nginx, WeasyPrint, OpenCV, ONNX Runtime, PyTorch + Ultralytics YOLO (training image only), Eclipse Mosquitto, Bootstrap 5, Chart.js. All front-end libraries are vendored — no CDN required.

**Quality:** about 2,450 tests on PostgreSQL and Redis, 100% line coverage of application code (enforced in CI), ruff, mypy, Trivy, pip-audit, ShellCheck, Hadolint; CI brings up the whole stack, checks backup, restore and security headers, and opens every page in a browser: JavaScript errors and WCAG 2.1 AA accessibility (axe-core).

## Deploying for a real farm

1. Create the settings file: `cp .env.example .env` (Windows: `copy .env.example .env`). Keep `DEMO_DATA=false` and `WEB_BIND=0.0.0.0`, set long random `DB_PASSWORD` and `REDIS_PASSWORD` **before the first start**; put the server's name or IP into `ALLOWED_HOSTS` and configure `EMAIL_*` for outgoing mail.
2. Start: `docker compose up -d --build`.
3. Check the configuration — there should be no `monitoring.W*` warnings: `docker compose exec web python manage.py check --deploy`.
4. Create the farm and its administrator (the password is asked interactively): `docker compose exec web python manage.py init_farm --name "My Farm" --email admin@farm.example`.
5. Replace the self-signed certificate with yours in `nginx/certs/` and set up off-site copies of backups with `scripts/export_backups.sh`.

The full guide — every setting, backups and point-in-time recovery, phone access in the local network, troubleshooting — is in [docs/en/DEPLOYMENT.md](docs/en/DEPLOYMENT.md).

## Documentation

Every document is available in English and Russian (the switch is at the top of each page).

| Document | Contents |
|---|---|
| [User guide](docs/en/USER_GUIDE.md) | Roles and day-to-day work |
| [Deployment and operations](docs/en/DEPLOYMENT.md) | `.env` settings, installation, commands, backups, troubleshooting |
| [Runbook](docs/en/RUNBOOK.md) | Incidents, point-in-time recovery, upgrades |
| [REST API](docs/en/API.md) | Authentication, status codes, endpoint map; schema in [openapi.yaml](docs/openapi.yaml) |
| [Data model](docs/en/DATA_MODEL.md) | Applications and ER diagrams |
| [Cameras and computer vision](docs/en/CV.md) | Counting, lab, model training and fine-tuning |
| [VetIS integration](docs/en/INTEGRATION_VETIS.md) | Protocol, configuration, simulator |
| [IoT sensors](mosquitto/README.md) | MQTT broker, connecting devices, TLS |
| [Threat model](docs/en/SECURITY.md) | What is protected and how |
| [Development](docs/en/DEVELOPMENT.md) | Local environment, tests, CI, repository layout |
| [Changelog](CHANGELOG.md) | Version history and upgrade steps |

## Limitations

- **Computer vision accuracy depends on the farm's data.** Without a custom model, counting and body condition scoring run on heuristics — a demonstration of the interface. Real accuracy needs annotated footage from the farm and fine-tuning ([docs/CV.md](docs/en/CV.md)).
- **Training runs on CPU.** Fine-tuning a small model takes minutes to hours; a GPU build is not part of the release.
- **Species-specific events** (lambing, shearing, milk yield, shoeing, etc.) are managed via the API and the admin site, without dedicated pages.
- **CIS state systems other than VetIS** receive data as a file the operator submits manually.
- **Cerberus reference data** on the VetIS test and production environments needs tuning against real responses ([docs/INTEGRATION_VETIS.md](docs/en/INTEGRATION_VETIS.md)).
- **User data is not translated automatically:** species, breeds, cost categories and notifications are stored in both languages, while animal names, groups and feeds stay in the language they were entered in (`DEMO_LANGUAGE=en` gives an English demo farm).

## Contributing

Suggestions and fixes are welcome: see [CONTRIBUTING.en.md](CONTRIBUTING.en.md) for the workflow and requirements. Report vulnerabilities as described in [SECURITY.en.md](SECURITY.en.md), not through public issues.

## License

The code is released under the [MIT](LICENSE) license. The `trainer` image used for model training includes Ultralytics YOLO, licensed under AGPL-3.0; the main application image contains no Ultralytics code — details in [docs/CV.md](docs/en/CV.md#5-licenses).

If this project helps your work or studies, you can cite it using [CITATION.cff](CITATION.cff).
