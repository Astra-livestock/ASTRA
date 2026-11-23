[Русский](CONTRIBUTING.md) | **English**

# Contributing to ASTRA

## Environment

How to start PostgreSQL and Redis, set up a virtual environment and run the development server is described in
[docs/en/DEVELOPMENT.md](docs/en/DEVELOPMENT.md#local-development). In short:

```bash
docker compose -f docker-compose.dev.yml up -d
```

```bash
pip install -r requirements-dev.txt
```

```bash
python manage.py migrate
```

```bash
python manage.py seed_test_data
```

Add `--language en` to the last command to get demo data in English.

## Workflow

1. Branch off `main`: `feature/<short-name>`, `fix/<short-name>`.
2. Small commits; the message says what changed and why
   ("COCO import: skip frames without an image"). Commit messages in the
   repository history are in Russian; English is welcome too.
3. Pull request into `main`; CI must be green and at least one reviewer must
   approve.

## What every change needs

| What | How to check |
|---|---|
| Tests for the new behaviour and for the fixed bug | `pytest` |
| 100 % line coverage of `apps/` | `pytest --cov=apps --cov-fail-under=100` |
| Style and common mistakes | `ruff check .` |
| Types | `mypy apps config` |
| Migrations in sync with the models | `python manage.py makemigrations --check --dry-run` |
| Up-to-date API schema (if the API changed) | `python manage.py spectacular --file docs/openapi.yaml` |
| Translations (if interface text changed) | `bash scripts/update-translations.sh`, then translate in `locale/en/LC_MESSAGES/*.po` |
| Documentation in both languages (if it changed) | edit `docs/*.md` and `docs/en/*.md` together |
| An entry in `CHANGELOG.md`, section `[Unreleased]` | by hand |

Lines that cannot run in the test environment are excluded from coverage only
with an explanation next to them (`# pragma: no cover — reason`). For hardware
SDKs (RealSense, ZED, pynvml) and external services, use stub modules via
`sys.modules` — see `apps/cameras/tests/test_cov_realsense.py` and
`apps/cv_lab/tests/test_cov_runner_branches.py` for examples.

## Where things are

| Task | Files |
|---|---|
| Model or field | `apps/<app>/models.py`, a migration, the serializer and the form; tenant-isolation and permission tests |
| API endpoint | `apps/<app>/views.py`, `urls.py`; the permission in `RBAC_MATRIX` (`apps/accounts/permissions.py`); `docs/openapi.yaml` |
| Interface page | `apps/<app>/web_views.py`, `web_urls.py`, `templates/<app>/`; the side-menu item is in `templates/base.html` |
| Camera counting | detection, tracker and zones in `apps/cv/pipelines/counting.py`; video processing in `apps/cv/video_processing.py`; review and reconciliation in `apps/cv/services.py` |
| CV Lab and model evaluation | `apps/cv_lab/` (metrics in `metrics/`, runs in `services/runner.py`, the `cv_evaluate` command) |
| VetIS exchange | `apps/integration/`: outbox and processing in `services.py`, operations in `operations/`, SOAP transport and simulator in `transport/` |
| Background tasks and schedule | `apps/<app>/tasks.py`; the schedule is `CELERY_BEAT_SCHEDULE` in `config/settings/base.py` |
| Configuration parameter | `config/settings/base.py`, `.env.example`, `docs/en/DEPLOYMENT.md` (and the Russian version) |
| Demo farm | `apps/accounts/management/commands/seed_test_data.py` and `_demo_*.py` |
| CI and releases | `.github/workflows/` (`ci.yml`, `tests.yml`, `release.yml`, `security-weekly.yml`) |

The invariants that must not be broken, and their tests, are listed in the
[README](README.en.md#data-invariants).

## Code rules

- **Farm isolation.** Every data query is limited to the user's farm; a UUID
  from another farm returns 404. The check lives in the queryset and in the
  model's `save()`.
- **Permissions.** New endpoints and pages are connected to the RBAC matrix
  (`apps/accounts/permissions.py`); role matrix tests are required.
- **Records are immutable.** A mistake is fixed with a correction or a
  cancellation that states the reason, never with UPDATE/DELETE.
- **Time is timezone-aware** (`django.utils.timezone`, ruff rule DTZ).
- **Data for JavaScript** goes only through the `json_script` filter (or
  `json.dumps` in the view), never `{{ data|safe }}`: otherwise the page gets a
  Python repr and XSS becomes possible. `apps/core/tests/test_cov_page_data.py`
  checks every page.
- **Accessibility.** A form field gets a `<label for="…">` matching the
  field's `id`; an icon-only link or button gets `aria-label` (and `title` for
  a tooltip); text colour needs a contrast of at least 4.5:1.
  `apps/core/tests/test_cov_a11y_templates.py` checks templates, and
  `scripts/browser_smoke.py` (axe-core) checks pages in a browser in CI.
- **Scripts and CSP.** An inline script is only `<script nonce="{{ csp_nonce }}">`;
  the browser does not run `onclick="…"` handlers or `javascript:` links. Events
  use `data-action="fn"` (+ `data-args='[…]'`), `data-change-action`,
  `data-autosubmit`, `data-confirm` (`static/js/actions.js`). A function used in
  `data-action` must be in the `ACTIONS` registry in `actions.js`.
  `apps/core/tests/test_cov_csp.py` checks this.
- **Interface text** goes through `gettext` / `{% translate %}`; Russian text
  outside translation tags fails `apps/core/tests/test_i18n.py`. The source
  language of the interface is Russian; every string needs an English
  translation in `locale/en`.
- **Secrets** come only from environment variables or `*_FILE` files, never
  from code or the repository. Absolute paths from a developer's machine must
  not get into the repository.
- **Dependencies** are pinned to exact versions in `requirements*.txt`, then
  `bash scripts/lock-requirements.sh`; Docker images are pinned by digest
  (`bash scripts/update-image-pins.sh`).

## Releasing a version

1. Move the entries from `[Unreleased]` to a new `## [X.Y.Z] — date` section in
   both `CHANGELOG.md` and `CHANGELOG.en.md`, and add "Upgrade steps".
2. Update the version in `config/settings/base.py` (`SPECTACULAR_SETTINGS["VERSION"]`)
   and the `docs/openapi.yaml` schema.
3. Tag `vX.Y.Z` on a commit in `main`. The
   [`release.yml`](.github/workflows/release.yml) workflow builds a source
   archive, an SBOM (CycloneDX) and checksums, and publishes a GitHub Release
   with notes in both languages from the two changelogs.

## Vulnerabilities

Do not report them in issues — see [SECURITY.en.md](SECURITY.en.md).
