[Русский](../DEPLOYMENT.md) | **English**

# Deployment and operations

Installing on a farm server, configuration, everyday commands, backups and troubleshooting. Incident procedures are in [RUNBOOK.md](RUNBOOK.md).

## Configuration (.env)

Without `.env` a demo stand starts. For a real farm, copy the template and set the passwords **before the first start** (`copy .env.example .env` on Windows):

```bash
cp .env.example .env
```

The full list with comments is in [`.env.example`](../../.env.example). The main settings:

| Setting | Default | Description |
|---|---|---|
| `DEMO_DATA` | `false` in the template, **`true` without `.env`** | `true` loads a demo farm into an **empty** database. Never on a server with real data |
| `DEMO_LANGUAGE` | `ru` | Demo data language: `ru` or `en` (animal names, groups, feeds and notifications in English) |
| `SECRET_KEY` | *empty* | If empty, it is generated automatically and kept in the `app_secrets` volume |
| `DB_PASSWORD` | `astra_db_password` | PostgreSQL password. **Applied only when the database is first created**. The default value triggers a warning at startup |
| `REDIS_PASSWORD` | `astra_redis_password` | Redis password |
| `ALLOWED_HOSTS` | `localhost,127.0.0.1,web` | Names and IP addresses the site is opened by |
| `CSRF_TRUSTED_ORIGINS` | *empty* | Needed only behind an external proxy or load balancer: `https://farm.example.com` |
| `WEB_BIND` | `0.0.0.0` in the template, **`127.0.0.1` without `.env`** | The address the site listens on: `0.0.0.0` for every computer and phone in the farm network, `127.0.0.1` for this computer only. This is why the demo without `.env` is not reachable from the network |
| `HTTP_PORT` / `HTTPS_PORT` | `80` / `443` | nginx ports on the host |
| `CERT_EXTRA_SAN` | *empty* | Extra names in the certificate: `DNS:farm.local,IP:192.168.1.10` |
| `CELERY_CONCURRENCY` | `2` | Number of background worker processes |
| `GUNICORN_WORKERS` | `4` | Number of web server processes. Each takes 120-135 MiB: keep `GUNICORN_WORKERS` × 135 MiB within 70% of `WEB_MEMORY_LIMIT`, otherwise a load spike can hit the limit and return 502 |
| `WEB_MEMORY_LIMIT` | `1g` | Memory limit of the `web` container. Use `1600m` for 8 workers |
| `EMAIL_BACKEND`, `EMAIL_*` | console | By default emails are written to the log; set SMTP for real delivery |
| `BACKUP_KEEP_DAYS` | `7` | How many days daily backups are kept |
| `BACKUP_PASSPHRASE` | *empty* | Backup encryption password (AES-256). **Keep it away from the server** |
| `BASE_BACKUP_KEEP` | `2` | How many weekly base backups are kept |
| `WAL_ARCHIVE_DAYS` | `30` | Safety limit for WAL retention (WAL is normally removed according to the oldest base backup) |
| `LOGIN_MAX_FAILURES` | `10` | Failed sign-in attempts before a 15-minute lockout |
| `VETIS_ENV` | `mock` | `mock` — simulator, `t2` — VetIS test environment, `prod` — production |
| `VETIS_BASE_URL` | T2 | VetIS service address. **Not derived from `VETIS_ENV`** — set the production address for `prod` (otherwise warning `integration.W002`) |
| `HERRIOT_ENABLED` | `True` in the template, **`False` without `.env`** | Master switch for sending to VetIS. With `False`, records are queued and sent once it is enabled |
| `CAMERA_AGENT_TOKEN` | *empty* | Secret of the camera agent on another computer (empty — the agent is disabled). Other `CV_*` settings are in [CV.md](CV.md) |
| `TRAINER_MEMORY_LIMIT` | `6g` | Memory limit of the training container (`training` profile) |
| `MQTT_ENABLED` | `False` | `True` — `/api/health/` checks the MQTT broker (`iot` profile) |
| `MQTT_PASSWORD` | `astra_mqtt_password` | The application's password in the MQTT broker. The default value triggers a warning |

Secrets can be passed as files (Docker secrets): `DB_PASSWORD_FILE`, `REDIS_PASSWORD_FILE`, `BACKUP_PASSPHRASE_FILE`, `SECRET_KEY_FILE`, `MQTT_PASSWORD_FILE`, `CAMERA_AGENT_TOKEN_FILE`. After changing `.env`, recreate the containers (no data is lost): `docker compose up -d`.

## Operations: commands, backups, deployment

All commands are run from the project folder. Failure procedures are in [RUNBOOK.md](RUNBOOK.md).

### What is running

| Service | Purpose |
|---|---|
| `nginx` | HTTPS, redirect from HTTP, static files, proxying to Django. `/media/` files are served only after a permission check (X-Accel-Redirect). While `web` restarts, a "Service temporarily unavailable" page is shown |
| `web` | Django (gunicorn). At startup it applies migrations, collects static files, prints configuration warnings and, with `DEMO_DATA=true`, loads the demo into an empty database |
| `celery-default` | Background tasks (`default`, `cv`, `cv_lab` queues): PDF, import, emails, backups, VetIS, CV inference and metrics |
| `celery-beat` | Schedule (time zone `Asia/Yekaterinburg`): backup at 02:00, base backup on Sundays at 03:00, health check every 15 minutes, VetIS, reminders, dictionaries |
| `db` | PostgreSQL 17 with continuous WAL archiving |
| `redis` | Task broker and cache (password-protected) |
| `certs` | One-off: creates a self-signed certificate in `nginx/certs/` if there is none |
| `celery-trainer` | `training` profile: model training and fine-tuning |
| `mosquitto`, `mqtt-consumer` | `iot` profile: MQTT broker and telemetry intake |
| `seaweedfs` | `storage` profile: S3 file storage |

**Only the nginx ports** (80/443) are published, plus MQTT in the `iot` profile (1883 — on `127.0.0.1` only by default, 8883 — TLS if configured). Data lives in Docker volumes: `pg_data` (database), `pg_wal_archive` (WAL), `media_files` (files, PDFs, datasets and model weights), `backup_data` (backups), `app_secrets` (keys), `static_files`, `redis_data`, `mqtt_auth` and `mosquitto_data` (`iot` profile).

### Everyday commands

| What | Command |
|---|---|
| Logs (JSON, UTC) | `docker compose logs -f web`, `docker compose logs -f celery-default` |
| Stop (data is kept) / start | `docker compose down` / `docker compose up -d` |
| Update with a backup, CI gate and rollback | `bash scripts/deploy.sh` (read [CHANGELOG.md](../../CHANGELOG.md), "Upgrade steps", before updating) |
| Simple update (no checks) | `git pull`, then `docker compose up -d --build` |
| A Django command | `docker compose exec web python manage.py <command>` |
| Database console | `docker compose exec db psql -U farmuser farmdb` |
| Full reset (deletes the database, files, backups and keys) | `docker compose down -v` |

| `manage.py` command | What it does |
|---|---|
| `init_farm --name "Green Farm" --email admin@farm.example` | Create a farm and its administrator; the password is asked interactively |
| `seed_test_data [--language en]` | Demo data (only with `DEBUG=True`; on a server add `--allow-demo-passwords`) |
| `createsuperuser` | A superuser for the service `/admin/` (not tied to a farm) |
| `set_maintenance --tenant <uuid>` / `--off` | Farm maintenance mode (changes are blocked) |
| `backup_now` / `backup_now --no-media` | Back up now |
| `refresh_vetis_dictionaries` | Update the VetIS dictionaries |
| `vetis_retry --status dead_letter [--tenant <uuid>] [--dry-run]` | Return failed VetIS records to the queue |
| `issue_support_token --email help@vendor.example --role support --tenant <uuid> [--hours 8] [--reason "..."]` | A temporary support token (up to 72 h) |
| `revoke_token --jti <uuid> --type support` | Revoke a token |
| `cv_hardware_report` | Hardware and libraries for cameras and CV |
| `camera_agent` | The camera agent on the computer with the cameras (`CAMERA_AGENT_TOKEN`) |
| `mosquitto_provision --tenant <uuid> --external-id <id> --print-password` | An MQTT account for a sensor ([mosquitto/README.en.md](../../mosquitto/README.en.md)) |
| `check --deploy` | Configuration check: default passwords, demo accounts, development values, VetIS environment |

### Backups and recovery

| What | When | Where |
|---|---|---|
| Verified `pg_dump` + file archive | every night at 02:00, kept for `BACKUP_KEEP_DAYS` | `backup_data` volume: `farmdb_*.dump`, `media_*.tar.gz` (`*.enc` when encrypted) |
| `pg_basebackup` base backup | Sundays at 03:00, `BASE_BACKUP_KEEP` are kept | `backup_data`: `base_*/` |
| WAL archive | continuously | `pg_wal_archive` volume |

If a backup fails, the WAL archive is not being written or a copy is too old, administrators receive an "ASTRA server problem" notification.

Manual backup and the list of copies:

```bash
docker compose exec web python manage.py backup_now
```

```bash
docker compose exec web ls -lh /backups
```

**A copy on another disk is mandatory:** Docker volumes live on the same disk as the database. The script copies new backups, `.env`, certificates and keys (schedule it with cron or Windows Task Scheduler; keep the medium somewhere safe — it holds passwords):

```bash
bash scripts/export_backups.sh /mnt/usb/astra-backups
```

**Restoring from a dump.** Warning: the current database is replaced entirely. The script first checks the dump (on error the database is left untouched), then makes a safety copy of the current database:

```bash
docker compose stop celery-default celery-beat
```

```bash
docker compose exec web bash scripts/restore.sh /backups/farmdb_YYYYMMDD_HHMMSS.dump --with-media /backups/media_YYYYMMDD_HHMMSS.tar.gz
```

```bash
docker compose restart web celery-default celery-beat
```

**Point-in-time recovery** (for example, to the second before an accidental mass deletion) uses a base backup and the WAL archive. A dry run that does not touch the working database, and the recovery itself:

```bash
bash scripts/pitr_restore.sh base_YYYYMMDD_HHMMSS --verify
```

```bash
bash scripts/pitr_restore.sh base_YYYYMMDD_HHMMSS --target-time "2026-11-12 14:30:00+03"
```

The detailed procedure is in [RUNBOOK.md, section 2](RUNBOOK.md#2-point-in-time-recovery-pitr). **Drills** (once a month): restore into a temporary database and compare, with a PASS/FAIL result:

```bash
docker compose exec web bash scripts/dr_drill.sh
```

### Deploying for a real farm

1. **Create `.env`** from the template and change:
   - `DEMO_DATA=false` (as in the template). Do not enable demo mode on a server with real data, even temporarily;
   - `DB_PASSWORD`, `REDIS_PASSWORD` (and `MQTT_PASSWORD` for sensors) — long random passwords, **before** the first start;
   - `ALLOWED_HOSTS` — the server's domain name or IP;
   - `EMAIL_*` — SMTP for emails (password reset, notifications);
   - `BACKUP_PASSPHRASE` — optional backup encryption password (keep it separately!).

   Do not keep `.env` in synced cloud folders (OneDrive, Dropbox).
2. **Start:** `docker compose up -d --build` (with the profiles you need: `--profile training`, `--profile iot`).
3. **Check the configuration** — there should be no `monitoring.W*` warnings:
   ```bash
   docker compose exec web python manage.py check --deploy
   ```
4. **Create the farm and its administrator** (the password is asked interactively):
   ```bash
   docker compose exec web python manage.py init_farm --name "Green Farm" --email admin@farm.example
   ```
   The administrator adds other staff in the "Administration → Users" menu. Staff can also submit a request at `/accounts/register/`, which the administrator approves (registration is open only when the server hosts a single farm).
5. **Make the first base backup** (otherwise point-in-time recovery is unavailable until Sunday):
   ```bash
   docker compose exec web python manage.py shell -c "from apps.monitoring.tasks import weekly_base_backup; weekly_base_backup()"
   ```
6. **TLS certificate.** Put `server.crt` (the full chain) and `server.key` into `nginx/certs/` (mode `600` for the key) and restart nginx: `docker compose restart nginx`. With a CA certificate you can enable HSTS: `SECURE_HSTS_SECONDS=31536000`.
7. **Set up copying of backups** to another medium (`scripts/export_backups.sh`).
8. **Internet access** — only through a VPN or with an IP restriction: the system is designed for the farm's local network ([SECURITY.md](SECURITY.md)).

For a real VetIS integration set `VETIS_ENV=t2` (test environment) or `prod`, the `VETIS_BASE_URL` address and the `VETIS_*` credentials — see [INTEGRATION_VETIS.md](INTEGRATION_VETIS.md). Cameras and model training — [CV.md](CV.md); sensors — [mosquitto/README.en.md](../../mosquitto/README.en.md).

### Phone access in the local network (tag scanner)

1. Find the computer's IP: `ipconfig` on Windows, `ip a` on Linux. For example, `192.168.1.10`.
2. Add to `.env` (`WEB_BIND=0.0.0.0` is already in the template; without `.env` the site is open on this computer only):
   ```
   WEB_BIND=0.0.0.0
   ALLOWED_HOSTS=localhost,127.0.0.1,web,192.168.1.10
   CERT_EXTRA_SAN=IP:192.168.1.10
   ```
3. Recreate the certificate (Linux, macOS, Git Bash — `rm nginx/certs/server.*`; PowerShell — `del nginx\certs\server.*`) and the containers: `docker compose up -d`.
4. On the phone open `https://192.168.1.10/m/scan/`. The browser camera works only over HTTPS.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `Bind for 0.0.0.0:80 failed: port is already allocated` | The port is taken (IIS, Skype, another web server). Set `HTTP_PORT=8080` and `HTTPS_PORT=8443` in `.env`, run `docker compose up -d` and open **https://localhost:8443** directly |
| `env_file … required` or an `env_file` parsing error | Docker Compose is too old. Version 2.24+ is required (`docker compose version`) |
| Browser: "Your connection is not private" | A self-signed certificate — normal for a local installation. Use a real certificate on a server |
| The site opens on the server but not from another computer or phone | Without `.env` the site is published on `127.0.0.1` only. Create `.env` from `.env.example` (it has `WEB_BIND=0.0.0.0`) and run `docker compose up -d` |
| `400 Bad Request` when opening by IP or domain | The name is not in `ALLOWED_HOSTS`. Add it to `.env` and run `docker compose up -d` |
| `403 CSRF verification failed` behind an external proxy | Add the site address to `CSRF_TRUSTED_ORIGINS` |
| "Service temporarily unavailable" | `web` is restarting or updating. If it lasts more than a couple of minutes — `docker compose logs --tail 100 web` |
| `web` stays in `starting` for a long time | Migrations are applied and demo data is loaded (up to 1–2 minutes). Follow it with `docker compose logs -f web` |
| `password authentication failed` after changing `DB_PASSWORD` | The password is applied only when the volume is created. Restore the old password or (losing all data) run `docker compose down -v` |
| A PDF report "hangs" while waiting | The background worker is not running: `docker compose ps celery-default`, `docker compose logs celery-default` |
| A training job does not start | `celery-trainer` is not running: `docker compose --profile training up -d --build celery-trainer`; follow it with `docker compose logs -f celery-trainer` |
| A sensor cannot connect to the broker | The account was not issued or the broker has not reloaded its files: `mosquitto_provision`, then `docker compose --profile iot kill -s HUP mosquitto` ([mosquitto/README.en.md](../../mosquitto/README.en.md)) |
| Sign-in is locked for 15 minutes | Brute-force protection (`LOGIN_MAX_FAILURES` failures in a row for an IP + email pair). Wait 15 minutes |
| Health check: `celery: error` | The worker is still starting or has crashed: `docker compose logs celery-default` |
| Windows: `exec /entrypoint.sh: no such file or directory` | The scripts got CRLF line endings. The repository stores them with LF (`.gitattributes`); clone again or run `git add --renormalize .` |
| An "ASTRA server problem" notification | Follow the notification text and [RUNBOOK.md](RUNBOOK.md) |
| You need to start from scratch | `docker compose down -v`, then `docker compose up -d --build` (deletes all data) |
