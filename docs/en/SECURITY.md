[Русский](../SECURITY.md) | **English**

# ASTRA — threat model and protections

## What we protect

| Asset | Why it matters |
|---|---|
| The farm's records (animals, events, veterinary care) | Legally significant data; sent to FGIS VetIS |
| Data of other farms on the same server | Tenant isolation |
| VetIS credentials (`VETIS_*`) | Allow submitting data on behalf of the farm |
| Staff personal data (full names, email) | Russian personal data law (152-FZ) |
| Keys (`SECRET_KEY`, the support token key, the TLS key, `BACKUP_PASSPHRASE`) | Forged sessions and tokens, decrypted backups |
| Backups | A full copy of the database |
| Camera video, frames and datasets | Images of the premises and the herd; model training data |
| `CAMERA_AGENT_TOKEN`, MQTT passwords (`MQTT_PASSWORD`, device accounts) | Submitting frames and telemetry on behalf of the farm |

## Trust boundaries

```
 Internet / VPN ─┐
                 ▼
 Farm LAN: browser, phone (PWA) ──HTTPS──► nginx ──(Docker network)──► web, celery ──► db, redis
                                                               └──► VetIS.API (HTTPS)
 camera agent (another PC) ──HTTPS + X-Agent-Token──► nginx
 IoT sensors ──MQTT 1883 (LAN) / 8883 (TLS)──► mosquitto ──► mqtt-consumer ──► db   [iot profile]
```

- A typical deployment lives in the farm's local network. Exposing it to the
  internet is allowed only through a VPN or with an IP filter in nginx.
- Only nginx ports are published; PostgreSQL and Redis stay inside the
  Docker network, and Redis requires a password (the cache is serialized
  with pickle).
- The server and the Docker host are trusted: access to the host means access
  to all data.
- MQTT broker: anonymous access is disabled; every device has its own account
  and an ACL limited to its own topics; port 1883 listens on `127.0.0.1` by
  default, and the farm network needs an explicit setting or TLS on 8883.

## STRIDE by component

| Threat | Where | Measures | Residual risk |
|---|---|---|---|
| **S** Password guessing | web and API sign-in | 15-minute lockout after `LOGIN_MAX_FAILURES` failures (IP + email); Django password validators; API limit of 30/min without sign-in | Slow distributed guessing — an external WAF is needed when exposed to the internet |
| **S** Forged JWT | API | Signed with `SECRET_KEY`; service roles only with a token signed by a separate key; revocation by jti | An access token lives 8 h (it is revoked on sign-out) |
| **S** Demo accounts with a well-known password | `DEMO_DATA=true` | Loaded only into an empty database; `monitoring.W002` warnings at startup and in notifications | The operator ignores the warnings |
| **T** Tampering with record history | events | Immutable events, corrections/cancellations with an audit trail; simple_history | A user with database access |
| **T** Linking to another farm's object | API, forms, import | FK filtering plus a check in the model's `save()` | No check at the database level |
| **T** XXE / forged VetIS response | integration | TLS, an explicitly safe XML parser | — |
| **R** Repudiation | all changes | `UserActionLog` (IP, user agent) written in the same transaction; model history | The log is kept for 3 years (`AUDIT_RETENTION_DAYS`) |
| **I** Reading another farm's data | API, web | Every query is limited to the farm; another farm's UUID → 404; isolation tests | — |
| **I** Files by direct link | `/media/` | Only after sign-in and a farm check (X-Accel-Redirect); PDFs live in the farm's folder | — |
| **I** Leaks in headers/errors | nginx, Django | `server_tokens off`, `DEBUG=False` in production (checked by `check --deploy`), health checks without error details | `/api/health/` shows service status without sign-in (no details) |
| **I** XSS / clickjacking | web | CSP (no external sources, vendored static files; inline scripts run only with the response nonce, `on…=` handlers are blocked), `X-Frame-Options: DENY`, nosniff, template auto-escaping | CSP allows `'unsafe-inline'` for styles (`style` attributes) |
| **I** Traffic interception | network | TLS 1.2+ (ECDHE, AEAD), HTTP→HTTPS; HSTS is enabled together with a CA certificate | A self-signed certificate in the LAN — MITM risk at first trust |
| **I** Secrets on disk | `.env`, volumes | Secrets from files (`*_FILE`), keys with `chmod 600`, encrypted backups | `.env` in synced cloud folders — **do not keep it there** |
| **D** Overload | web | API limits (300/min per user), heavy work in Celery, cached health checks | No protection against network DDoS |
| **D** Large or dangerous uploads | attachments, import | 50 MB limit (nginx) for all requests except video and dataset archive uploads; type and size checks, row and decompressed-size limits for Excel | — |
| **E** Privilege escalation | roles | One RBAC matrix for the API, web pages and menu; service roles cannot be assigned in the interface; users cannot deactivate themselves | A Django superuser is outside the farm roles |
| **E** Support access | support tokens | Only `issue_support_token` on the server, TTL ≤ 72 h, revocation, audit | — |
| **S** Spoofed camera agent | agent API | Shared secret `CAMERA_AGENT_TOKEN` (constant-time comparison); empty means the agent is disabled | One secret for all agents of a farm |
| **S** Spoofed sensor | MQTT | One account per device (PBKDF2-SHA512 hash), ACL: publishing only to its own topics (verified: another topic is dropped) | The password stored on the device |
| **T** Tampering with telemetry | `iot_telemetryrecord` | Immutable records: a model check and a PostgreSQL trigger on UPDATE/DELETE; idempotency by `message_id` | The database owner can disable the trigger |
| **D** Video uploads | video processing, CV Lab | `CV_VIDEO_MAX_SIZE_MB` limit in the application, in nginx (on these two addresses only) and in the browser before sending; content-based type check (libmagic), processing in the `cv` queue | Long processing of large clips keeps a worker busy |
| **E** Foreign code during training | `trainer` image | Packages only from `requirements-training.lock` with hashes, `YOLO_AUTOINSTALL=false`; a separate container that serves only the training queue | Pretrained weights are downloaded by Ultralytics from the internet on first run |

## Accepted risks

1. Self-signed TLS in the local network (HSTS stays off until a CA certificate is installed).
2. `/api/health/` is available without sign-in (load balancers and monitoring need it) and reveals no details.
3. Farm isolation is not duplicated at the database level.
4. CSP with `'unsafe-inline'` for styles (`style` attributes in templates). Scripts come only
   from the server itself or are inline with the current response nonce: an injected `<script>`
   or `onclick` does not run.
5. A leaked access token stays valid for up to 8 hours unless the user signs out (revoke it with `revoke_token`).
6. Base CV models in the registry (`ModelVersion` without a farm) are shared by the server and
   visible to all farms. Only a superuser can change or delete them, as with the breed directory.
   Fine-tuned models and models added through the API belong to a farm and are not visible to
   other farms.
7. Unencrypted MQTT on 1883 with `MQTT_TCP_BIND=0.0.0.0` — only in an isolated farm network;
   otherwise use TLS on 8883 (`mosquitto/README.en.md`).
8. The `trainer` image (PyTorch, Ultralytics — AGPL-3.0) is not scanned by Trivy in CI: it is an
   internal tool enabled by the `training` profile and publishes no services. Its packages
   (`requirements-training.lock`), like the main lock and the development tools, are checked
   by pip-audit in CI; PyTorch `+cpu` builds are not on PyPI and are skipped.
9. Trivy findings accepted with a review date are listed in `.trivyignore` (currently libxml2 in the
   nginx image, used only by the XSLT and njs modules that are not loaded; review by 31 Dec 2026).

## Reporting a vulnerability

Through a private channel to the repository owner, never in public issues —
see [SECURITY.en.md](../../SECURITY.en.md) for the procedure and response times.
