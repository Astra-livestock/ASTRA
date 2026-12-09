[Русский](../RUNBOOK.md) | **English**

# ASTRA — operations runbook

What to do in typical incidents, and scheduled procedures. All commands run on
the server, in the project folder. On Windows use Git Bash.

The server reports problems itself. The `system_health_check` task sends
administrators an "ASTRA server problem" notification every 15 minutes while a
problem lasts. The notification text tells which section of this runbook to read.

| Notification / symptom | Section |
|---|---|
| "The latest database backup was made N h ago", "There are no database backups", "The nightly database backup was not created" | [1. Backups](#1-daily-backups) |
| "There is no pg_basebackup base backup", "The latest base backup was made N days ago" | [2. PITR](#2-point-in-time-recovery-pitr) |
| "WAL archiving is not working" | [3. WAL archive](#3-wal-archiving-is-not-working) |
| "Low disk space" | [4. Disk](#4-low-disk-space) |
| "Background tasks are not running" | [5. Celery](#5-background-tasks-are-not-running) |
| "N events have not been sent to VetIS for more than N h", "VetIS exchange problems" | [6. VetIS](#6-vetis-queue) |
| "The TLS certificate expires" | [7. Certificate](#7-tls-certificate) |
| The site does not open, 502/503 | [8. Site unavailable](#8-site-unavailable) |
| A failed update | [9. Update and rollback](#9-update-and-rollback) |

---

## 1. Daily backups

Every night at 02:00 a `pg_dump` of the database and an archive of uploaded files are made.

- The dump is verified (`pg_restore --list`) before old copies are removed.
- Retention is `BACKUP_KEEP_DAYS` (7 days by default).
- If `BACKUP_PASSPHRASE` is set, copies are encrypted (AES-256, `*.enc` files).
  **Keep the passphrase away from the server:** an encrypted backup cannot be restored without it.

```bash
docker compose exec web python manage.py backup_now          # back up now
docker compose exec web ls -lh /backups                      # list of copies
bash scripts/export_backups.sh /mnt/usb/astra-backups        # copy to another disk
```

A copy on another medium is mandatory. Docker volumes live on the same disk as
the database: if it fails, both the database and the backups are lost. Schedule
`export_backups.sh` with cron or Windows Task Scheduler:

```bash
bash scripts/export_backups.sh /mnt/usb/astra-backups              # dumps, files, keys
bash scripts/export_backups.sh /mnt/usb/astra-backups --with-pitr  # + base backup and WAL
```

The script checks the SHA-256 of every file against the source (sums go to
`SHA256SUMS`), copies a file again if the previous copy broke off, and fails if
anything is not copied, including the `app_secrets` keys. Without `--with-pitr`,
after losing the server you can restore only to the time of the last dump (nightly
by default); with `--with-pitr`, to any moment up to the last exported WAL segment.
Choose the mode by the farm's acceptable data loss (RPO). In the S3 profile the
`media_*` archive also contains the storage objects; after restoring on a new
server, put them back into the bucket:
`docker compose exec web python manage.py upload_media_to_storage`.

Restoring from a dump. The script checks the dump, makes a safety copy of the
current database (if the copy fails, nothing is replaced), restores the dump into
a separate database and checks it. Only then are the databases swapped by name;
the previous one stays as `farmdb_before_<time>`, and the script prints the
rollback command. If the restore breaks off (damage inside the dump, no disk
space), the working database is not changed. Drop the previous database once
the new one is verified:

```bash
docker compose exec web bash scripts/restore.sh /backups/farmdb_YYYYMMDD_HHMMSS.dump \
    --with-media /backups/media_YYYYMMDD_HHMMSS.tar.gz
docker compose restart web celery-default celery-beat
docker compose exec db dropdb -U farmuser farmdb_before_YYYYMMDD_HHMMSS   # later
```

`bash scripts/restore_drill.sh` (run in CI) checks that a restore is reversible.

A drill once a month (restore into a temporary database, PASS/FAIL result):

```bash
docker compose exec web bash scripts/dr_drill.sh
```

## 2. Point-in-time recovery (PITR)

A daily dump can lose up to a day of data. There is a more precise method: a base
backup plus a continuous WAL archive. With them, the database can be returned to
**any second** after the base backup was made — for example, to the moment right
before an accidental mass deletion.

**How it works:**

- `weekly_base_backup` runs `pg_basebackup` into `/backups/base_<time>/` every Sunday at 03:00.
- The latest `BASE_BACKUP_KEEP` copies are kept (2 by default).
- PostgreSQL copies every completed WAL segment to the `pg_wal_archive` volume
  (the `postgres/archive_wal.sh` script).
- Segments older than the oldest kept base backup are removed. The marker for
  this is the `/backups/.wal_keep_from` file.

Make a base backup outside the schedule (for example, right after installation):

```bash
docker compose exec web python manage.py shell -c \
  "from apps.monitoring.tasks import weekly_base_backup; weekly_base_backup()"
```

**Verification, once a month.** The working database is not touched: the copy is
restored into a temporary volume, the script shows the data and deletes everything.

```bash
bash scripts/pitr_restore.sh base_YYYYMMDD_HHMMSS --verify
```

Expected output: `redo done`, `archive recovery complete`, a table with the number
of farms and animals, then the line `PASS`.

**Restoring the working database:**

1. Choose a base backup made **before** the target moment:
   `docker compose exec web ls /backups`.
2. Decide on the recovery moment with a time zone, for example `2026-11-12 14:30:00+03`.
   The database returns to its state at that second; everything done later is undone.
3. Run:
   ```bash
   bash scripts/pitr_restore.sh base_YYYYMMDD_HHMMSS --target-time "2026-11-12 14:30:00+03"
   ```
   Step by step, the script:
   - stops the stack;
   - copies the current data into the `<project>_pg_data_pre_pitr_<time>` volume;
   - unpacks the base backup and adds the WAL that has not been archived yet;
   - replays WAL up to the given moment;
   - starts the application.

   Without `--target-time` the database is restored to the latest available
   moment. This is needed when data files are damaged but the WAL archive is intact.
4. Check the data in the interface.
5. **Make a new base backup immediately** (command above). After PITR the
   database starts a new timeline, and the old copies do not apply to it.
6. Once you are sure everything is fine, remove the safety volume:
   `docker volume rm <project>_pg_data_pre_pitr_<time>`.

**If the recovery did not complete:** see `docker compose logs db`.

A common cause is a missing WAL segment: archiving was interrupted, or the chosen
copy is older than `.wal_keep_from`. To return to the previous state:

```bash
docker compose stop
docker run --rm -v <project>_pg_data_pre_pitr_<time>:/from:ro -v <project>_pg_data:/to \
  postgres:17-alpine sh -c 'find /to -mindepth 1 -delete && cp -a /from/. /to/'
docker compose up -d
```

## 3. WAL archiving is not working

```bash
docker compose logs --tail 50 db | grep archive_wal
docker compose exec db psql -U farmuser farmdb -c "SELECT * FROM pg_stat_archiver"
```

- **"already in the archive with different content".** The cluster was recreated
  (`down -v` without removing the archive volume), and old segments get in the way
  of new ones. Make sure new base backups are being created. Then move the old
  archive aside and clear the `pg_wal_archive` volume.
- **No space left.** See section 4.

While archiving is broken, PostgreSQL **does not remove** segments from `pg_wal`,
and the database disk grows. This is deliberate so that no WAL is lost, but the
fix must not be delayed.

## 4. Low disk space

```bash
docker system df -v
docker compose exec web du -sh /backups/* | sort -h | tail
```

- Lower `BACKUP_KEEP_DAYS` or `BASE_BACKUP_KEEP` in `.env`.
- Remove old images: `docker image prune -f`. `deploy.sh` does this after a
  successful update.
- Lower `WAL_ARCHIVE_DAYS` (the safety limit for WAL retention, 30 days by default).
- Move backups to another disk (`export_backups.sh`) and remove old ones from the volume.

## 5. Background tasks are not running

```bash
docker compose ps celery-default celery-beat
docker compose logs --tail 100 celery-default celery-beat
docker compose restart celery-default celery-beat
```

Sign of recovery: `celery` reports `ok` at `https://<server>/api/health/`
(a heartbeat younger than 10 minutes).

## 6. VetIS queue

The "VetIS exchange" page (`/sync/outbox/`):

- **Sending error** (`failed`) — retried automatically with a growing pause.
- **Requires manual handling** (`manual`) — VetIS rejected the data. Fix the data
  (according to the error text) and click "Retry".
- **Dead letter queue** (`dead_letter`) — attempts are exhausted. Find the cause
  in the sync log, then click "Retry".

If VetIS is entirely unavailable (an outage at Rosselkhoznadzor), records pile up
and are sent automatically when the service returns. Nothing needs to be done.

## 7. TLS certificate

Put `server.crt` (the full chain) and `server.key` into `nginx/certs/`, then:

```bash
chmod 600 nginx/certs/server.key
docker compose restart nginx
```

To recreate the self-signed certificate, delete `nginx/certs/server.*` and run
`docker compose up -d`.

## 8. Site unavailable

```bash
docker compose ps                         # which services are not Up / not healthy
docker compose logs --tail 100 web nginx
curl -k https://localhost/api/health/
```

While `web` restarts or updates, nginx shows a "Service temporarily unavailable"
page. Up to a minute is normal.

## 9. Update and rollback

```bash
bash scripts/deploy.sh            # to origin/main, if CI is green for that commit
bash scripts/deploy.sh v1.2.0     # to a tag
```

A version is accepted only if `web` becomes healthy and passes
`manage.py release_check`: the database, Redis, a reply from the Celery workers
(and S3/MQTT, if enabled), and the background worker executes a control task. If
the build, `docker compose up` or the acceptance fails within 5 minutes,
`deploy.sh` rolls back the code and the image by itself and checks the previous
version with the same acceptance. Database migrations are **not** rolled back.
The script prints the command that restores the safety backup made before the
update, with the exact file name (including `.enc`); the operator decides
whether to run it.

**PostgreSQL minor upgrade** (for example, 17.11 → 17.12). The image is pinned by
digest in `docker-compose.yml`; `scripts/update-image-pins.sh` writes the new digest.
The data format does not change between minor releases, so the database volume is reused.
If the PostgreSQL release notes say to rebuild indexes, a migration does it
(for 17.12 it is `core.0011`, a REINDEX of the three animal search GIN indexes).
Take a new base backup right after the upgrade, so that PITR starts from the new version:

```bash
docker compose exec web python manage.py shell -c \n  "from apps.monitoring.tasks import weekly_base_backup; weekly_base_backup()"
docker compose exec db postgres --version   # check the version
```

**Security releases.** The `Security weekly` workflow (`.github/workflows/security-weekly.yml`)
checks the pinned versions every Monday with no code changes: pip-audit over all lock files,
Trivy over the application and nginx images, and the lag of Django and the images (PostgreSQL,
nginx, Redis, Python) behind the latest patch releases (`scripts/check_release_lag.py`; locally,
`python scripts/check_release_lag.py`). GitHub emails a failed run to the repository owner.
To update: Django via `requirements.txt` and `bash scripts/lock-requirements.sh`, images via
`bash scripts/update-image-pins.sh`, then the tests and `deploy.sh`. The nginx image is built from
`nginx/Dockerfile`: the official image pinned by digest plus an Alpine package upgrade at build
time, so `deploy.sh` rebuilds it together with the application. Also subscribe to the
security announcements: the `django-announce` mailing list and the
[PostgreSQL security page](https://www.postgresql.org/support/security/).

## 10. Keys and secrets

- `.env` holds the database and Redis passwords and `BACKUP_PASSPHRASE`. File mode `600`.
- A copy of `.env` is needed to restore on a new server (`export_backups.sh` saves
  it). Keep the medium somewhere safe.
- The VetIS key (`VETIS_*`) and `nginx/certs/server.key` — mode `600`.
- Secrets can be passed as files (Docker secrets): `DB_PASSWORD_FILE`,
  `REDIS_PASSWORD_FILE`, `SECRET_KEY_FILE`, `BACKUP_PASSPHRASE_FILE`.
- **Do not keep `.env` in synced cloud folders** (OneDrive, Dropbox):
  the passwords end up on third-party servers.
