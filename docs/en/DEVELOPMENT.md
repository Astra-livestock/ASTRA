[Русский](../DEVELOPMENT.md) | **English**

# Development

Local environment, tests, quality checks, CI and the repository layout. Rules for changes are in [CONTRIBUTING.en.md](../../CONTRIBUTING.en.md).

## Local development

The application runs from a Python virtual environment, while PostgreSQL and Redis run in Docker (`docker-compose.dev.yml`, project `astra-dev`, ports bound to 127.0.0.1 only). **Requirements:** Python 3.12+, Docker.

```bash
cp .env.example .env
```

```bash
docker compose -f docker-compose.dev.yml up -d
```

```bash
python -m venv venv
```

Activate the environment: Windows — `venv\Scripts\activate`, Linux and macOS — `source venv/bin/activate`. Application dependencies and tools (pytest, ruff, mypy):

```bash
pip install -r requirements-dev.txt
```

```bash
python manage.py migrate
```

```bash
python manage.py seed_test_data
```

Demo data in English (animal names, groups, feeds, notifications): `python manage.py seed_test_data --language en`.

Development server (http://127.0.0.1:8000):

```bash
python manage.py runserver
```

Background tasks run in a separate terminal (Windows needs `--pool=solo`):

```bash
celery -A config worker -l info -Q default,cv,cv_lab --pool=solo
```

Scheduler (optional):

```bash
celery -A config beat -l info --scheduler django_celery_beat.schedulers:DatabaseScheduler
```

- Locally the `config.settings.dev` settings are used: DEBUG, HTTP, simplified passwords, emails to the console, readable logs.
- **PDF generation does not work on Windows without Docker:** WeasyPrint needs the GTK libraries. Install the [GTK runtime](https://github.com/tschoonj/GTK-for-Windows-Runtime-Environment-Installer) or check PDFs in the Docker stack.
- **Model training locally** goes through the `trainer` image (`docker compose --profile training …`); PyTorch and Ultralytics are deliberately left out of `requirements.txt`.

**Translations.** The source language of the interface is Russian. New text in templates is wrapped in `{% translate %}` / `{% blocktranslate %}`, in Python in `gettext` / `gettext_lazy`, in static JS in `gettext()`. Text that is created in the database (notifications, species and breed directories) stores both languages: `*_en` fields and `apps.core.i18n.bilingual`. Then the catalog is updated and compiled (in a Linux container with gettext): `bash scripts/update-translations.sh`; after that, add the English translations to `locale/en/LC_MESSAGES/*.po` and run the script again. The test `apps/core/tests/test_i18n.py` rejects Russian text outside translation tags and untranslated strings.

**Dependencies.** Direct dependencies are listed in `requirements.txt` (and `requirements-training.txt` for the training image); exact versions with hashes are in `requirements.lock` and `requirements-training.lock`. After a change, regenerate the lock files (in a Linux container): `bash scripts/lock-requirements.sh`. Docker images are pinned by digest; update them with `bash scripts/update-image-pins.sh`.

## Tests and quality

About 2,700 pytest tests (PostgreSQL and Redis, as in production; SQLite is not used). Line coverage of the application code is 100 %; CI rejects changes that lower it.

| Kind | Where | What it checks |
|---|---|---|
| Models and record rules | `test_models*.py`, `test_services*.py`, `test_immutability.py`, `test_concurrency.py` | Correction and cancellation chains, state recalculation, immutability of events and telemetry, concurrent corrections |
| API and permissions | `test_api*.py`, `test_rbac*.py`, `test_closed_by_default.py`, `test_*security*.py` | The role matrix for every endpoint and page, 401/403/404, farm isolation, token revocation, service tokens |
| Web and templates | `test_web*.py`, `test_*html_smoke.py`, `apps/core/tests/test_templates_exist.py` | Pages and forms under each role; every template referenced by the code exists |
| VetIS | `apps/integration/tests/` | Outbox, AMS, retries, transport errors, reconciliation, safe XML parsing, "silent" errors with a traceback |
| Cameras and CV | `apps/cameras/tests/`, `apps/cv/tests/` | Adapters, the tracker and line crossings (property-based), ONNX inference: both output formats, the inverse letterbox transform |
| Lab and training | `apps/cv_lab/tests/` | Format import, mAP against COCOeval, train/val splits, the fine-tuning pipeline (ONNX export, version registration, fine-tuning from `.pt`), JSON without NaN |
| IoT | `apps/iot/tests/` | Topic and payload parsing, idempotency, the database trigger, broker accounts (hash checked against `mosquitto_passwd`), API security |
| Operations | `apps/monitoring/tests/` | Health checks (including the MQTT broker), backups, configuration checks |
| Internationalization | `apps/core/tests/test_i18n.py`, `apps/accounts/tests/test_cov_demo_english.py` | Every interface string is translated; English demo data contains no Cyrillic |
| API contract | `test_openapi*` | The schema is generated without warnings and matches `docs/openapi.yaml` |

```bash
pytest
```

```bash
pytest --cov=apps
```

```bash
ruff check .
```

```bash
mypy apps config
```

```bash
python manage.py makemigrations --check --dry-run
```

After an API change, update the schema: `python manage.py spectacular --file docs/openapi.yaml`. Tests connect to the database with the credentials from `.env`; override them with `TEST_DB_HOST`, `TEST_DB_USER`, `TEST_DB_PASSWORD`, `TEST_REDIS_URL`, `TEST_BROKER_URL`.

**Load test** (against a running stack; budget: p95 < 500 ms and no 5xx errors): `pip install locust==2.32.4`, then `locust -f loadtests/locustfile.py --host https://localhost --headless -u 20 -r 5 -t 2m`.

**Browser check** (against a running stack or `runserver` with `seed_test_data` data): `pip install -r requirements-e2e.txt`, `python -m playwright install chromium`, then `SMOKE_PASSWORD=… python scripts/browser_smoke.py --base-url http://127.0.0.1:8000 [--lang en]`. The script signs in as the demo farm administrator, visits every page in Chromium and fails on JavaScript errors or WCAG 2.1 A/AA violations of critical/serious impact (axe-core); the report is `browser-smoke-report.json`.

**CI** ([`.github/workflows/ci.yml`](../../.github/workflows/ci.yml)) on every push:

- **test** ([`tests.yml`](../../.github/workflows/tests.yml), the same suite runs on release): ruff, mypy, migrations, `check --deploy`, pytest with coverage on PostgreSQL 17 and Redis 7;
- **infra:** `docker compose config`, image pinning by digest (all profiles), up-to-date lock files, ShellCheck, Hadolint;
- **stack-smoke:** the stack starts "as a user would start it", health checks, protected files, backup, DR drill, security headers, the maintenance page, PITR `--verify`, a browser check of every page in Russian and English (`scripts/browser_smoke.py`);
- **security-scan:** pip-audit (both lock files, `requirements-dev.txt` and `requirements-e2e.txt`), Trivy (dependencies, the application image, third-party images; CRITICAL/HIGH). Accepted findings with a review date are listed in `.trivyignore`.

### Test reports and DOI

**Where to get the reports.** Every CI run keeps artifacts (Actions tab → the run → Artifacts; kept for 90 days, also when the run fails):

- `test-reports` — `junit.xml` (the result of every test), `coverage.xml` (Cobertura), `htmlcov/` (HTML coverage), `summary.md` and `summary.json` (tests, passed, failed, skipped, line coverage, commit, environment); the same summary is shown on the run page;
- `browser-smoke` — `browser-smoke-ru.json` and `browser-smoke-en.json` from the browser check.

The versioned report is part of the GitHub Release for tag `vX.Y.Z`: [`release.yml`](../../.github/workflows/release.yml) runs the same suite on the tagged commit (no release is created unless it passes) and attaches `astra-X.Y.Z-junit.xml`, `-coverage.xml`, `-coverage-html.tar.gz`, `-test-summary.md`, `-test-summary.json` and `-openapi.yaml`; all files are listed in `SHA256SUMS.txt`, and the summary is added to the release notes. Integrity check: `sha256sum -c SHA256SUMS.txt`.

The same reports locally: `pytest --cov=apps --cov-report=xml:reports/coverage.xml --cov-report=html:reports/htmlcov --junitxml=reports/junit.xml`.

**DOI via Zenodo.** Archive metadata is in [`.zenodo.json`](../../.zenodo.json) (before the first release, replace the placeholder in `creators` with the authors: `Family name, Given name`, affiliation, optionally `orcid`); citation data is in [`CITATION.cff`](../../CITATION.cff).

1. Make the repository public (Zenodo archives public repositories only).
2. Sign in to [zenodo.org](https://zenodo.org) with GitHub, open Settings → GitHub and switch the repository on.
3. Push a tag (`git tag v2.2.0 && git push origin v2.2.0`): once the GitHub Release is published, Zenodo archives the tagged sources and mints a DOI (the report files stay in the GitHub Release, which the archive description points to).
4. Put the concept DOI (all versions) and the version DOI into `CITATION.cff` — the `identifiers` template is commented out there — and optionally a DOI badge in the README.

## Repository layout

```
├── apps/
│   ├── accounts/          # farms, users, roles (RBAC), registration, audit, sign-in protection
│   ├── core/              # animals, groups, breeds, identifiers, attachments, import/export, PWA
│   ├── events/            # immutable events: weighings, transfers, culling
│   ├── veterinary/        # veterinary actions, drugs, plans
│   ├── species_*/         # species modules: small ruminants, dairy/beef cattle, horses
│   ├── analytics/         # dashboards, charts, PDF reports (WeasyPrint)
│   ├── notifications/     # notifications and email
│   ├── integration/       # VetIS: outbox, transport (SOAP/simulator), operations, dictionaries, reconciliation
│   ├── cis/               # exports to government systems of CIS countries, country profiles
│   ├── cameras/           # cameras: adapters (USB, RTSP, RealSense, ZED 2i), recording, camera agent
│   ├── cv/                # head counting, video processing, condition scoring, model registry (ONNX)
│   ├── cv_lab/            # CV Lab: datasets, annotation, metrics, YOLO training and fine-tuning
│   ├── iot/               # IoT devices, telemetry, MQTT consumer, broker accounts
│   ├── feed/              # feed warehouse
│   ├── rations/           # rations and assignments
│   ├── finance/           # costs, revenue, production cost
│   ├── licensing/         # licenses, plan features, support tokens
│   └── monitoring/        # health checks, backups, base backups, server checks
├── config/                # settings (base / dev / prod / test), celery, gunicorn, urls, date formats
├── locale/                # English translation of the interface (gettext)
├── templates/             # HTML templates (Bootstrap 5)
├── static/                # PWA, CV annotator, vendored JS/CSS (no CDN)
├── models/                # manifest of pretrained models (weights are downloaded separately, scripts/download_models.py)
├── mosquitto/             # MQTT broker (iot profile): configuration, startup, instructions
├── nginx/                 # reverse proxy + TLS, maintenance page
├── postgres/              # postgresql.conf, pg_hba.conf, WAL archiving
├── seaweedfs/             # S3 storage (storage profile)
├── scripts/               # entrypoint, backups, PITR, DR drill, deploy, lock files, camera SDKs, camera check
├── loadtests/             # Locust load test
├── docs/                  # guide, deployment, API, data model, CV, VetIS, security; en/ — in English
├── .github/workflows/     # CI
├── Dockerfile             # app and trainer images
├── docker-compose.yml     # production stack with the training, iot and storage profiles
├── docker-compose.dev.yml # PostgreSQL + Redis for local development
├── .env.example           # configuration template
├── requirements*.txt / requirements*.lock
└── CHANGELOG.md
```
