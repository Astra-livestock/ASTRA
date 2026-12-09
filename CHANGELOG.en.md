[Русский](CHANGELOG.md) | **English**

# Changelog

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Before updating a server, read the version's **"Upgrade steps"** section.

## [Unreleased]

### Upgrade steps

- Migration `cv.0007` adds the frame number and video time to counting
  events; events recorded before the upgrade leave these fields empty.
- Migration `cv.0008` adds a count purpose to counting sessions and uploaded
  videos; existing records get "Full group recount", so their reconciliation
  with the register does not change.
- Migration `cv.0009` adds a recording time to counting sessions and
  uploaded videos and, to headcount reconciliations, the number of animals
  that changed in the group after the recording. Existing reconciliations get
  0; their register snapshot is not recalculated.
- Crossing counts after the upgrade may be lower than before: a tracker bug
  is fixed (see "Fixed"). On the ICAERUS passage at the full frame rate
  (9 fps) the count changed by at most 2 of 160 crossings; at 4.5 and 3 fps
  the undercount grew more (`docs/en/CV.md`, section 4.6). For fast passages,
  choose the frame step so that at least about 9 frames per second are
  processed.
- New optional `.env` settings: `CV_CANDIDATE_SCORE` (0.05) and
  `CV_UNDERCOUNT_WARN_SHARE` (0.15); the defaults work without changes.
- The nginx image is now built locally (`nginx/Dockerfile`), so update the
  server with `scripts/deploy.sh` or `docker compose up -d --build`. If `.env`
  sets `NGINX_IMAGE`, remove it: the variable is no longer used.

### Security

- The PostgreSQL image is updated to 17.12 (`postgres:17-alpine`, new
  digest); the weekly patch-release lag check passes again.
- GitHub Actions are updated to their Node 24 releases (checkout 7,
  setup-python 7, upload-artifact 7, download-artifact 8, hadolint 3.5).
- The nginx image is updated to 1.30.8 (`nginx:1.30-alpine`, new digest):
  libxml2 2.13.9-r3 with the fix for CVE-2026-86144, and libxslt 1.1.43-r4.
  The temporary CVE-2026-86144 exception is removed from `.trivyignore`.
- Django 5.2.20 (a security release of the 5.2 branch).
- `filelock` 4.4.1 in the training image dependencies (CVE fixes over
  4.2.10, which PyTorch pulled in).
- Updated digests of the python:3.12-slim, PostgreSQL 17.12, nginx 1.30.8,
  Redis 7, Mosquitto 2.0.21 and SeaweedFS 3.80 images.
- **The nginx image is built from `nginx/Dockerfile`:** the official
  `nginx:1.30-alpine` pinned by digest plus `apk upgrade` at build time.
  Alpine fixes for OpenSSL, busybox and libxml2 come out before the official
  image is rebuilt; they now reach deployments at once (Trivy: 13 HIGH
  findings in the official image, 0 in the built one). `deploy.sh` rebuilds
  nginx together with the application, and CI checks the built image. The
  `NGINX_IMAGE` variable is no longer used.

### Added

- **Frame and time for every counting event.** An event stores its frame
  number and its time from the start of the uploaded video; on the session
  page the time links to the annotated video (or the source file) at that
  moment, so the reviewer can see each counted crossing. The fields are in
  the events API and the CSV report. Previously, events from a video kept
  only the processing time.
- **Count purpose: group recount or moving part of the group.** Only a full
  group recount is reconciled with the recorded headcount. When part of the
  group is moved, the confirmed number is compared with the expected number
  given by the operator, and no false headcount discrepancy is raised. The
  purpose and expected number are set in the session form and on video
  upload, and are available in the API (`purpose`, `expected_count`,
  `expected_difference`).
- **Possible undercount signal.** The model also returns weak boxes (from
  `CV_CANDIDATE_SCORE`, 0.05); they are not counted, but the session stores
  their share. If it is at least `CV_UNDERCOUNT_WARN_SHARE` (15%), the
  reviewer sees a "Possible undercount" warning; the API has
  `weak_candidate_share` and `possible_undercount`. The threshold is based on
  an experiment (`docs/en/CV.md`, section 4.6). Counted crossings do not
  change.
- **Leave-one-video-out validation and counting ablations.**
  `scripts/experiment_icaerus.py export-yolo --fold` prepares the
  leave-one-video-out split; `scripts/experiment_passage.py` computes, on the
  same detections, the passage count at frame steps 1/2/3, a comparison with
  ByteTrack and the undercount signal; `scripts/experiment_lovo_table.py`
  builds the summary. Procedure and results: `docs/en/CV.md`, section 4.6.
- **Comparison of YOLO generations.** The experiment scripts train and
  evaluate YOLOv5u, YOLOv8, YOLOv10, YOLO11 and YOLO26 (n/s/m) under one
  protocol; `scripts/experiment_generations.py` builds a summary over folds
  and external datasets, `scripts/experiment_latency.py` measures CPU latency
  separately from the evaluation, and `scripts/experiment_passage.py` adds a
  tracker variant whose missing-frame tolerance is multiplied by the frame
  step. Procedure: `docs/en/CV.md`, section 4.7.
- **NMS-free models (YOLOv10, YOLO26).** The ONNX backend understands the
  `yolo_end2end` output (`[1, 300, 6]`: final boxes, no NMS is run), so such
  models are used the way they were designed. `scripts/experiment_icaerus.py`
  exports them in this form and records the output format in the model
  metadata; fine-tuning in the CV lab takes the format from the output of the
  exported model instead of always recording `yolo`.
- **"The model found no animals" warning.** If a trained model returned no
  boxes at all, not even weak ones, the review page and the API
  (`no_candidates`) say so separately: the weak-box share is undefined in
  this case, and an empty result often means the frame does not suit the
  model (viewing angle, altitude, lighting).
- **External open datasets for evaluation.** `scripts/import_icaerus_images.py`
  loads into the CV lab the ICAERUS "sheep in different conditions" images
  (Zenodo 18889623) and the "goats" images (Zenodo 14929694), both CC BY 4.0;
  sources, checksums and contents are in `docs/en/DATASETS.md`.

### Changed

- **The repository is renamed to `ASTRA` and moved to the `Astra-livestock`
  organization:** the address is `https://github.com/Astra-livestock/ASTRA`,
  and the former addresses redirect. Links in the README, `CITATION.cff` and
  templates are updated.
  The raw materials of the computer-vision evaluation (S1–S9) are published
  as a separate release, `supplementary-s1-s9`; local paths in them are
  replaced with `<repo>`. The `supplementary/` folder describes each file,
  names the tables and figures of the article it supports, and holds SHA-256
  checksums (`SHA256SUMS`) for verifying the downloaded archives.
- README (RU and EN): the exact tracker deduplication rule, the frame-rate
  requirement, reconciliation at the recording time, the results of the
  leave-one-video-out validation and of the comparison of YOLO generations,
  the experiment scripts. The issue chooser sends vulnerabilities to
  SECURITY.md; the description in `CITATION.cff` and `.zenodo.json` is
  corrected: the VetIS exchange is implemented for Herriot.
- **Reconciliation with the register at the recording time.** The group
  headcount and the register snapshot are taken from the history of the
  animal records at the recording time, not at the time of the reviewer's
  decision: transfers and exits between the passage and the review of the
  video no longer cause a false discrepancy. The recording time is entered
  when a video is uploaded (default: upload time); for a live camera it is
  the session start; the API has a `recorded_at` field. The reconciliation
  shows how many animals changed in the group's records after the recording
  (`changed_since_recording`).
- `docs/en/DATASETS.md`: AUTH-Sheep is cited by its version 1.0 Zenodo
  record (10.5281/zenodo.13843376), whose files match record 17486513; the
  SHA-256 example for `video1.mp4` is corrected.
- `scripts/experiment_figures.py`: figure values are rounded half up, as in
  the tables; frame examples carry panel labels (a) and (b).
- The README, the user guide and the data model (RU and EN) describe the
  count purpose, the frame and time of events and the possible undercount
  warning.
- **A heuristic detector result cannot be confirmed unchanged.** The
  heuristic is meant for demonstration only, so such a session has no
  "Confirm" button and the API returns 400: only a number the reviewer
  entered after checking the video goes into the register, or the result is
  rejected.
- CV lab evaluation (`cv_evaluate`): in a dataset annotated with boxes, a
  frame without boxes now enters the count with a ground truth of 0 (no
  animals) instead of being skipped; the summary adds the weak-box share
  (`count_weak_share`) and the number of frames without a single box
  (`count_no_candidate_images`), and `per_image.csv` adds a `weak` column.
- Experiment image `scripts/experiment_gpu.Dockerfile`: Ultralytics 8.4.200
  (all compared generations are trained with one version: YOLOv5u, YOLOv8,
  YOLOv10, YOLO11, YOLO26).
- Difficult frames where all boxes are weak are now saved during video
  processing for a trained model too (at most 50 per video): before, the
  model dropped weak boxes itself and such frames were never found. The
  annotated video still shows only the boxes that take part in counting.

### Fixed

- **The tracker counted a crossing one observation early.** A new track got
  its box centre in the history twice, so the rule "a track must be at least
  `min_track_length` frames long" (3 by default) was met already at the
  second observation. The history length now equals the number of
  observations, as `docs/en/CV.md` describes. An animal that crosses the line
  before the third observation of its track is not counted.

## [2.2.0] — 2026-11-20

### Upgrade steps

1. Make a backup: `docker compose exec web python manage.py backup_now`.
2. `docker compose up -d --build`. New migrations are applied when `web` starts;
   they fill in the English names of existing species, breeds and cost
   categories automatically. Breeds added by hand can be translated in the breed
   directory ("Name in English" field).
3. If the stand ran without `.env` and was opened from other computers or
   phones, create `.env` from `.env.example` (it has `WEB_BIND=0.0.0.0`):
   without `.env` the site now opens on the server itself only.
4. PostgreSQL is upgraded to 17.12 (new image digest, the database volume is
   reused); migration `core.0011` rebuilds the animal search GIN indexes. Take
   a base backup right after the upgrade (docs/en/RUNBOOK.md, section 9).
5. The web server now starts at most 4 gunicorn workers by default. If `.env`
   sets `GUNICORN_WORKERS` above 5, raise `WEB_MEMORY_LIMIT`
   (docs/en/DEPLOYMENT.md).
6. Migrations `cv.0005`–`0006`, `accounts.0009`, `notifications.0003`,
   `cv_lab.0003`. Counting sessions "Awaiting review" get the time they were
   sent for review; completed ones get their review outcome restored from the
   last journal entry. New counts reach the register only after the
   reviewer's decision (see "Changed"). Lab references built from operator
   corrections are marked as indirect and are no longer used in accuracy
   metrics by default.

### Security

- Django 5.2.19 (fixes an unauthenticated denial of service), PostgreSQL
  17.12, fresh builds of nginx 1.30 and Redis 7. nginx 1.30.7 fixes HTTP/2,
  HTTP/3, SSL and resolver vulnerabilities (CVE-2026-121810, -123007,
  -123633, -113425, -118899, -123634).
- Shared base CV models (without a farm) can be changed and deleted only by a
  superuser, as with the breed directory; a farm administrator gets 403.
- A camera recording error message is shown as text; `actions.js` calls only
  functions from the `ACTIONS` registry; the page header no longer outputs
  `actions` unescaped.
- Tenant isolation crawl test (`test_cov_tenant_crawl.py`): every API list and
  every page with an identifier, opened as another farm, including writes to
  shared objects.
- Weekly `Security weekly` workflow: pip-audit, Trivy and the lag of pinned
  versions behind the latest patch releases (`scripts/check_release_lag.py`).

### Added

- **Operator review of counts.** The camera result is preliminary ("Awaiting
  review"); it becomes the record after a decision: "Confirm unchanged",
  "Correct" (with a reason) or "Reject". Every decision is an immutable
  journal entry and an action-log entry; API actions `confirm`, `correct`,
  `reject`, `corrections`. Farm setting "Camera counts are reviewed by another
  employee" (off by default).
- **Reconciling counts with the herd register.** Counting sessions and
  uploaded videos have a target group; a confirmed count is compared with the
  group's headcount in the register, a register snapshot is stored, and a
  discrepancy sends a notification. The register is never changed
  automatically: a discrepancy is closed with links to transfer or culling
  events. "Headcount reconciliations" page, an open-discrepancies card on the
  farm health dashboard, camera check in group occupancy.
- **Review quality** (`/review-quality/`, CSV): shares of counts confirmed,
  corrected and rejected, time to review, size and reasons of corrections,
  discrepancies with the register — by model and by detector kind.
- **Reproducible evaluation in the CV Lab.** Mapping between model and
  annotation classes (`keep_classes`, `class_map`, `class_agnostic`), mAP at a
  0.001 threshold and P/R/counts at the operating threshold, per-image
  counting (MAE, RMSE, MAPE, bias, breakdown by image tag), run provenance
  (weights SHA-256, dataset fingerprint, parameters, versions, hardware), run
  comparison with a paired per-image table, a ZIP with the materials, the
  `cv_evaluate` and `cv_import_mot` commands (video with MOT track annotation
  → images and a passage reference), re-running the model over video for
  passage metrics.
- `scripts/generate_sample_video.py` writes the crossing reference
  `<video>.gt.json`; end-to-end test "video → count → review →
  reconciliation".
- Open datasets for evaluation: `scripts/fetch_eval_datasets.py` and
  `docs/en/DATASETS.md` (sources, CC BY 4.0 licences, checksums).
- Reproducible YOLO11 experiment on ICAERUS: `scripts/experiment_icaerus.py`
  (YOLO export with a by-video split, ONNX export, seeded fine-tuning, model
  registration) and `scripts/experiment_gpu.Dockerfile`, a GPU training
  environment for research that is not shipped; steps in `docs/en/CV.md`, 4.5.
- `manage.py cv_import_coco_video`: a sample of frames from a video with
  per-frame COCO annotation (seed, downscaling, target classes, the
  `other_species` tag) for cross-dataset evaluation on AUTH-Sheep;
  `scripts/experiment_figures.py` builds the experiment figures from
  `cv_evaluate` outputs only.

- **Browser check in CI** (`scripts/browser_smoke.py`): every page is opened
  in Chromium through nginx with production settings, in Russian and English;
  JavaScript errors and accessibility violations of critical/serious impact
  (axe-core) fail the build.
- **The whole project in two languages.** Species, breeds and cost categories
  store English names (`name_en`); notifications keep their title and text in
  both languages. The selected language is saved in the profile
  (`User.language`): emails are sent in it, and it is restored when the user
  signs in on another device.
- Dates, times and amounts are shown in the format of the selected language
  (`config/formats`).
- An English demo farm: `seed_test_data --language en`, or `DEMO_LANGUAGE=en`
  for the Docker stand.
- English documentation: `docs/en/`, `CONTRIBUTING.en.md`, `SECURITY.en.md`,
  `CHANGELOG.en.md`; issue and pull request templates in both languages; release
  notes on GitHub in both languages.
- The MIT license (`LICENSE`). The `trainer` image still includes Ultralytics
  YOLO under AGPL-3.0 — see the README, "License".
- **One-command start.** `docker compose up -d --build` without a `.env` file
  brings up a demo stand with test data (`DEMO_DATA` defaults to `true`; the
  `.env.example` template for a production server has `false`).
- README in Russian and English (`README.en.md`) with screenshots; details moved
  to `docs/DEPLOYMENT.md`, `docs/DEVELOPMENT.md`, `docs/API.md`,
  `docs/DATA_MODEL.md`. Added `CITATION.cff`.
- The counting line on the video processing frame is marked with an IN arrow;
  the upload form explains which side of the line counts as the way in.

### Changed

- **Russian and English READMEs rewritten:** key project facts, camera
  count review, configuration, data invariants with their tests, a command
  and script reference, limitations; no decorative icons. Warnings in
  DEPLOYMENT are written as text.
- **No way around the review.** The status and values of a counting session
  can no longer be changed with `PATCH`; recorded values
  (`confirmed_count_*`) are `null` until the reviewer decides; a draft cannot
  be corrected.
- Camera counting uses polygon and gate zones the same way as video
  processing, filters detector classes (the model's `keep_classes`), stores
  the run parameters and library versions; falling back to the heuristic is
  marked "demo". Video processing calls the detector once per frame.
- Group headcount is computed the same way everywhere (active, sick,
  quarantine): group list, API, analytics, farm health.
- CV Lab: fine-tuning metrics refer to the best epoch (the `best.pt`
  weights), training uses a fixed seed.

- **CSP without `'unsafe-inline'` for scripts.** Inline scripts run only with
  a nonce that changes in every response; `onclick=` handlers and
  `javascript:` links were replaced with `data-action`, `data-autosubmit` and
  `data-confirm` attributes (`static/js/actions.js`). The browser does not run
  a script injected into the page. The API documentation (`/api/docs/`) uses
  the Swagger UI variant without an inline script.
- **Dependencies with security fixes.** Training image: onnx 1.18.0 → 1.23.2
  (model parsing vulnerabilities CVE-2026-34447 and others, fixed in
  1.21–1.22). Test tools: pytest 9.2.0 (CVE-2025-71176), pytest-django 4.14.0,
  pytest-cov 7.1.0. CI runs pip-audit on both lock files and
  `requirements-dev.txt`: Trivy does not read the training image lock.
- **The demo stand is not reachable from the farm network.** Without `.env`
  the site ports (and SeaweedFS storage ports) are published on `127.0.0.1`
  only; `WEB_BIND=0.0.0.0`, already in `.env.example`, opens the site to the
  network. In demo mode every page, including sign-in and registration, shows a
  "Demo mode" notice.
- Russian interface wording without anglicisms and internal names (bbox,
  overlay, live, multi-camera, immutable, `CostEntry`, etc.); the English
  translation was proofread in full, with about 300 new strings added.
- Object labels in the admin site are translated, and their dates use the
  interface language format.

### Fixed

- **Restore is reversible.** `restore.sh` restores the dump into a separate
  database, checks it, and only then swaps the databases by name; the previous
  one stays as `farmdb_before_<time>`. A failed safety copy, damage inside the
  dump or a lack of disk space leaves the working database untouched. Drill:
  `scripts/restore_drill.sh` in CI.
- **Off-site copy.** `export_backups.sh` checks the SHA-256 of every file
  (`SHA256SUMS`), copies a file again after a broken copy, and fails if the keys
  are not copied; `--with-pitr` exports the base backup and WAL. In the S3 profile
  the `media_*` archive includes the storage objects; `manage.py
  upload_media_to_storage` puts them back.
- **Update acceptance.** `deploy.sh` accepts a version through `manage.py
  release_check` (database, Redis, Celery workers and a control task), rolls back
  on a build, `docker compose up` or acceptance failure, and prints the exact
  safety copy name, including `.enc`.
- **Live camera recording.** A stop accepted by another web server process is
  passed to the process that runs the recording; a recording stopped at its limit
  finishes by itself; after a server restart the recording gets the "Partial" or
  "Failed" status with an explanation (`reconcile_recordings`, every 5 minutes).
- **Recording to S3.** The storage is detected correctly (files used to stay on
  disk while the recording counted as ready); a recording is ready only after its
  files are uploaded and their size checked; on failure it gets "Failed" and a
  "Retry upload" button.
- Exports to state systems (RU, KZ, BY, UZ, KG) fetch identifiers in one
  subquery: the number of queries does not depend on the number of animals.
- Every page has one `h1` heading (screen reader navigation to the heading).

- **Interface accessibility (WCAG 2.1 AA).** Form labels are associated with
  their fields (about 200 fields), icon-only buttons and links and close
  buttons have names for screen readers, and the first Tab stop is a "Skip to
  content" link, and wide tables can be scrolled with the keyboard. Colours with insufficient contrast were replaced: a darker
  ochre for buttons and badges, darker grey and blue text on the beige
  background, lighter menu section headings. An axe-core check of 152 pages in
  Russian and English finds no violations.
- **The vaccination coverage bar on the "Herd health" page was empty** in
  Russian: the width was written with a decimal comma (`24,1%`), which the
  browser rejects.
- **A fine-tuned model was visible to other farms on the server.** A model
  trained in the CV lab on a farm's frames now belongs to that farm: it does
  not appear in the registry, the model choice for counting, or lab jobs of
  other farms. Base models stay shared. Existing fine-tuned models are
  assigned to their farm by a migration.
- **Videos larger than 50 MB could not be uploaded in the Docker stack:** nginx
  rejected the request before the application, although the video limit is
  2 GB (`CV_VIDEO_MAX_SIZE_MB`), and the page showed "Network error". nginx now
  takes the limit from the same variable for video and dataset archive uploads
  and streams the file to the application; the pages show the limit and reject
  an oversized file before sending it. Dataset import in the CV lab checks the
  size.
- **CV lab: the frame annotator, training charts and run metrics did not
  work.** Data for JavaScript was embedded in the page in a non-JSON format the
  page could not read. A class name in an imported dataset could also run a
  script for another user of the same farm. The data is now passed as escaped
  JSON.
- Server check messages, VetIS, finance and feed messages, field labels in
  reconciliation conflicts, product units and the country name in government
  reporting were shown only in Russian.
- **The "gate entry" demo clip was counted as an exit:** the recommended
  counting line pointed so that movement from left to right counted as OUT. The
  line was reversed — entry now counts as IN.
- **Camera, CV and CV Lab pages did not load data.** The API accepted only JWT,
  while the pages call it with the session cookie — the lists of cameras,
  recordings, videos and counting sessions got 401. Session authentication was
  added to the default authentication classes (JWT stays first: an anonymous
  request still gets 401 with `WWW-Authenticate: Bearer`), and CSRF is checked.
- **Buttons on these pages could not change anything.** JavaScript read the CSRF
  token from a cookie, but the `csrftoken` cookie is HttpOnly. The token is now
  provided in `<meta name="csrf-token">` of the base template.
- **Processing of an uploaded video did not start** (415): the video API
  accepted only multipart, while the page starts processing with a JSON request.
- **Video was not processed on a fresh installation:** processing required the
  farm to already have a camera. Now an inactive virtual camera "Uploaded
  videos" is created when there are no cameras.
- The "CSV" and "Overlay MP4" links on a processed video page led to 404: the
  templates had no `MEDIA_URL` (the `media` context processor is now enabled).
- **CV files did not open (404):** protected serving of `/media/` knew only
  attachments, photos and PDFs. Now source videos, CSV and annotated videos,
  difficult frames, dataset frames, the live processing preview, camera
  recordings and lab reports open for their own farm; another farm still gets 404.
- **Analytics dashboard:** the average weight is drawn as a separate line for
  each species (sheep and cattle are not mixed); a loading error shows a message
  instead of an empty chart; the events block no longer breaks labels in a narrow
  column.
- **Waiting for background tasks no longer hangs:** Excel import, PDF
  generation, dataset progress and CV runs stop with a clear message if a task
  is lost or does not start.
- Dates on the camera recordings page are shown in the interface language.
- **Video counting without a trained model always gave 0:** the heuristic
  detector's confidence never reached the threshold. Now an animal that takes
  up a few percent of the frame passes the default threshold.
- **The page of a finished video reloaded endlessly.** Statuses, stages and
  event directions are shown in the interface language; the "Stop" button is
  hidden for finished processing.
- The live processing preview was not saved if the path to the `media` folder
  contained non-ASCII characters (Windows).
- Amounts and stock are shown with thousands separators and short units (kg, t,
  L, pcs) on the finance, feed warehouse and ration pages.
- Some components lacked styles (page headers, metric cards, empty states, soft
  badges) — the styling was restored.
- Wide tables scroll horizontally on a phone; the language switch in the mobile
  header is readable on the dark background.
- The memory usage label in the CV Lab showed " MB" without numbers.
- The browser tab icon (a request for `/favicon.ico` returned 404).
- A typo in the reasons for difficult frames (Russian interface).

## [2.1.0] — 2026-11-14

English interface, a release kit (user guide, security policy, automatic
release publishing), demo data for every farm section, and tests covering all
application code. Bugs found while bringing coverage to 100 % were fixed — see
"Fixed".

### Upgrade steps

1. Make a backup: `docker compose exec web python manage.py backup_now`.
2. `docker compose up -d --build` — the `locale/` folder is part of the image.
   There are no new migrations or environment variables.

### Added

- **English interface.** An RU / EN switch in the side menu, in the phone header
  and on the sign-in and registration pages (a cookie for a year). All pages,
  messages, form and API errors, model and admin labels, and texts in page
  scripts and the CV annotation editor are translated — about 2600 strings
  (`locale/en`). The interface is Russian by default; the REST API answers in
  the `Accept-Language` language; background tasks (PDF, import) run in the
  language of the user who started them.
- `scripts/update-translations.sh` updates and compiles the translation
  catalogs; the test `apps/core/tests/test_i18n.py` checks that the catalog is
  complete and that there is no Russian text outside translation tags.
- A release kit: a user guide (`docs/USER_GUIDE.md`), `CONTRIBUTING.md`, a
  vulnerability reporting policy (`SECURITY.md`), issue and pull request
  templates. The `release.yml` workflow, triggered by a `vX.Y.Z` tag, checks the
  version, builds a source archive, CycloneDX SBOMs of the dependencies and the
  image, SHA-256 checksums, and publishes a GitHub Release with notes from this
  file.
- Demo data (`seed_test_data`) for feed, rations, finance, sensors and
  government reporting: feed warehouses and batches with a transfer, a ration
  with a week of issues, revenue and costs, scales and a climate sensor with
  readings, an animal registry export. These sections used to be empty on the
  demo stand.
- Tests: 100 % line coverage of application code (the CI threshold was raised
  from 80 %).

### Fixed

- Finance API: creating a cost centre, cost category, production batch, batch
  member or cost allocation
  (`POST /api/cost-centers/`, `/api/cost-categories/`, `/api/production-batches/`,
  `/api/batch-animals/`, `/api/cost-allocations/`) ended with a 500 error.
- A cost centre and a production batch could reference a parent centre of
  another farm; such a link is now rejected, as for other records.
- Actions in the "Government reporting", "Feed", "Finance" and "Rations"
  sections were written to the audit log with the nginx proxy address instead
  of the user's address.
- An export to government systems of the "transfers", "disposals",
  "identification devices" or "full" type (via the API) silently contained the
  animal registry; now the task fails with "type is not supported yet".
- The administrator received a VetIS exchange problem notification as many
  times as there were new problem events — now there is one summary per farm.
- mAP in the CV Lab was computed differently depending on the environment: with
  PyTorch installed — via torchmetrics, without it — via COCOeval (a difference
  of up to 0.05). Now the reference COCOeval is always used.
- The ROC curve with a single class in the annotations was shown with
  AUC = NaN; the metric is now marked as unavailable.
- If the weights of a counting or condition scoring model failed to load (no
  runtime, no file or a wrong format), counting silently returned zero and
  condition scoring returned a 500 error. Now the heuristic is used and a warning
  is logged.
- The email subject and the import page titles still had the old product name.
- The live preview of uploaded video processing did not appear: the temporary
  frame file had the `.jpg.tmp` extension, and OpenCV refused to write it.
- The "Stop" button of a CV Lab live session did not stop the session before
  the end of the set duration: the loop did not re-read the status from the
  database.
- An uploaded dataset import file (COCO/YOLO/VOC/CSV) stayed in the server's
  temporary folder; it is now deleted after the import.
- The run PDF report failed if the confidence histogram did not have exactly one
  more bin edge than bins; such a histogram is now skipped.
- Reconstructing a coloured point cloud without open3d failed if the filter
  removed at least one outlier: the points were filtered but the colours were not.
- Partial errors of background recording (dropped frames, file write failures)
  did not reach `RecordingSession.partial_errors`.
- Recording with depth (`depth_video`, `rgb_plus_depth`) on a camera without a
  depth sensor (USB, RTSP, video file) now runs as `rgb_video` right away, as
  documented, instead of accumulating capture errors.
- "Camera busy": waiting for an already open camera that is busy with a
  recording or a capture is now limited by the request timeout instead of
  lasting forever.
- Stopping a partially finished (PARTIAL) multi-camera session again stopped
  its recordings once more and overwrote the result.

## [2.0.0] — 2026-11-12

New farm modules — cameras and computer vision with model training and
fine-tuning, IoT sensors, feeding, finance, exports to government systems of CIS
countries — and a lot of work on security, data reliability, operations, tests
and documentation.

### Upgrade steps

1. **Make a backup** before updating: `docker compose exec web python manage.py backup_now`.
2. **Redis now has a password.** Set `REDIS_PASSWORD` in `.env` (otherwise the
   default value is used and a warning is printed at startup).
3. **`docker compose up -d --build`** recreates all services, including `db`: it
   got `pg_hba.conf` (the replication permission for base backups) and access to
   the backup volume. If WAL archiving was configured before version `687791e`,
   `db` must be recreated in any case.
4. **Make the first base backup right away** (otherwise PITR is unavailable until
   Sunday): `docker compose exec web python manage.py shell -c "from apps.monitoring.tasks import weekly_base_backup; weekly_base_backup()"`.
5. **`WAL_ARCHIVE_DAYS`**: if `.env` has `7`, raise it to `30` — the limit must
   be greater than `7 × BASE_BACKUP_KEEP` days.
6. **`DEMO_DATA`** is now `false` in the template, and demo data is loaded only
   into an empty database. Deleted demo accounts are no longer restored.
7. **`HERRIOT_ENABLED=False` no longer loses events**: they pile up in PENDING
   and are sent once it is enabled. If the integration was turned off, all
   accumulated events go to VetIS after it is turned on.
8. **`VETIS_BASE_URL`** is not derived from `VETIS_ENV` — set the production
   address for `prod` (check `integration.W002`).
9. **`scripts/deploy.sh`** installs only a commit with a successful CI run:
   `gh auth login` is needed on the server (or `--force`).
10. Running outside Docker with `config.settings.prod`: `ALLOWED_HOSTS` is
    required (an empty value is a configuration error).
11. Migration `core/0008` leaves an animal with a single primary identifier
    (extra "primary" flags are cleared, the records are kept).
12. **New modules** create their tables with migrations when `web` starts; the CIS
    country directory is filled by migration `cis/0002`. The new farm field
    "country" defaults to `RU`.
13. **The roles** `owner` and `accountant` are new; existing users' permissions
    do not change. See the README, "Roles and permissions".
14. **`celery-default`** listens to the `default,cv,cv_lab` queues — it is
    recreated by `docker compose up -d --build`.
15. **Model training** is a separate service: `docker compose --profile training
    up -d --build celery-trainer` (an image of ~3 GB, PyTorch CPU and Ultralytics
    under AGPL-3.0 — `docs/CV.md`, "Licenses"). Without it, training jobs wait in
    the queue and everything else works.
16. **IoT sensors** — the `iot` profile: before the first start set
    `MQTT_PASSWORD` (and `MQTT_ENABLED=True` to check the broker in
    `/api/health/`), then `docker compose --profile iot up -d`. The procedure is
    in `mosquitto/README.md`.
17. The `CHANNELS_ENABLED` flag was removed (it was not used); the line can be
    deleted from `.env`.

### New modules

- **Cameras and computer vision** (`cameras`, `cv`, `cv_lab`): USB and IP (RTSP)
  cameras, Intel RealSense, ZED 2i and video files; a camera agent for another
  computer; counting animals at a passage (detector, tracker, line) with operator
  confirmation; video processing; body condition scoring.
- **CV Lab**: datasets (YOLO/COCO/VOC/CSV import, frames from video and cameras),
  built-in annotation, model runs and metrics (mAP by the reference COCOeval,
  PR/ROC, a confusion matrix, counting MAE), a PDF report.
- **Training and fine-tuning** of YOLO models in a separate `trainer` image: a 20 %
  validation split (deterministic), per-epoch metrics, fine-tuning from the
  previous version's `.pt`, export to ONNX and registration of a new model version
  (draft → validation → "in production"). The main image runs the model with ONNX
  Runtime — without PyTorch and Ultralytics. Verified with real training: the
  result matches Ultralytics output to the pixel.
- **IoT sensors** (`iot`, the `iot` profile): the Mosquitto broker, an account and
  ACL for every device (`mosquitto_provision`), telemetry intake with replay
  protection, immutable records (a database trigger), the "IoT sensors" page.
- **Feeding** (`feed`, `rations`): a feed warehouse — batches, expiry dates,
  movements, stock, the feeding horizon, a "Feed running low" widget; rations and
  their assignment to groups.
- **Finance** (`finance`): cost centres and categories, costs and revenue,
  production batches, production cost; CSV export.
- **CIS government reporting** (`cis`): country profiles (RU, KZ, BY, UZ, KG),
  export files for government systems (CSV/JSON/XML), a submission log.
- The `owner` and `accountant` roles; module permissions in the single RBAC matrix.

### Security

- `/media/` files only after sign-in and a farm check (X-Accel-Redirect).
- Farm isolation: FKs are limited to the user's farm in serializers and checked in
  `save()` of every model with a farm, including species-specific events.
- Sign-in brute-force protection; revocation of the access token on sign-out; a
  separate key for service tokens; password validators on every path.
- CSP without external sources (vendored static files), a safe XML parser for
  VetIS responses, Redis with a password, secrets from files (`*_FILE`), keys with
  mode `600`.
- Threat model — `docs/SECURITY.md`.

### Data and records

- Correction/cancellation only through `/correct/` and `/cancel/`; the original
  event is locked, so concurrent corrections no longer fork the chain.
- Cancelling a culling restores the previous status (sick, quarantine).
- Cancelled and replaced events are excluded from analytics.
- Excel/SELEKS import in the background, row-by-row errors, no failure on
  concurrent imports.

### VetIS

- An honest outbox: retries for up to ~1.5 days, DEAD_LETTER, MANUAL, CANCELLED;
  the `/sync/outbox/` page with "Retry" and reconciliation conflicts; `vetis_retry`.
- A strict payload contract (pydantic), GUIDs only from `VetisEntityRef`.

### Operations

- Verified backups, encryption, export to an external medium, a safe
  `restore.sh`; a weekly base backup and PITR (`scripts/pitr_restore.sh`).
- Monitoring with notifications to the administrator; healthchecks for every
  service; an nginx maintenance page; `deploy.sh` with a CI gate and rollback.
- JSON logs (UTC), including Celery; Docker log rotation; resource limits.
- Images pinned by digest, Python packages by hash; a multi-stage image.

### Dependencies

- Celery 5.7, kombu 5.7 (`[redis]`), redis-py 8.1, psycopg 3.3, structlog 26,
  django-structlog 11, gunicorn 27, drf-spectacular 0.30 and others.

### API

- OpenAPI: `/api/schema/`, Swagger UI `/api/docs/`, `docs/openapi.yaml`.
- An invalid UUID in a filter returns 400 instead of 500; pagination of history
  and attachments.
- In production — JSON only (the Browsable API in dev); the `phase` field was
  removed from `/api/health/`.

### Quality

- ~1750 tests (concurrency, PDF, commands, species modules, "closed by default",
  forms, OpenAPI, the training pipeline, ONNX inference, MQTT, existence of every
  template), coverage ≥ 80 % in CI, ruff (DTZ/B/S110/DJ), mypy + django-stubs,
  ShellCheck, Hadolint, a stack smoke test, Trivy, a Locust load test.

## [1.7.0] — 2026-11-09

### Upgrade steps

- **Dev environment:** `docker-compose.dev.yml` got the project name `astra-dev`.
  The volumes are now `astra-dev_pg_data_dev`; the old local database in the
  `<folder>_pg_data_dev` volume is no longer attached. Move it
  (`pg_dump`/`pg_restore`) or delete it: `docker volume rm diplom_pg_data_dev`.
  The default dev database password is `astra_db_password` (it used to be
  `FarmSecure2026!`).
- **Production compose:** ports 5432 and 6379 are no longer published on the
  host. External tools (pgAdmin, backups from the host) go through
  `docker compose exec db …` or an SSH tunnel.
- **Horse species module:** `species_horse` → `species_equine`. If
  `Tenant.species_modules` still holds the old code, select the modules again in
  "Administration → Settings".
- `celery` without `DJANGO_SETTINGS_MODULE` uses `config.settings.dev`; in Docker
  the value is set explicitly.

### Added

- VetIS.API integration: AMS state machine, SOAP/WS-Security, dictionaries,
  reconciliation, simulator.
- One-command installation, automatic generation of `SECRET_KEY` and the
  certificate.

## [1.6.0] — 2026-04-12

- PWA tag scanner, herd health dashboard, security and data isolation fixes.
