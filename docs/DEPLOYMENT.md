**Русский** | [English](en/DEPLOYMENT.md)

# Развёртывание и эксплуатация

Установка на сервер хозяйства, настройка, ежедневные команды, бэкапы и решение проблем. Порядок действий при инцидентах — [RUNBOOK.md](RUNBOOK.md).

## Настройка (.env)

Без `.env` поднимается демо-стенд. Для реального хозяйства скопируйте шаблон и задайте пароли **до первого запуска** (`copy .env.example .env` на Windows):

```bash
cp .env.example .env
```

Полный список с комментариями — [`.env.example`](../.env.example). Основные параметры:

| Параметр | По умолчанию | Описание |
|---|---|---|
| `DEMO_DATA` | `false` в шаблоне, **`true` без `.env`** | `true` — загрузить демо-хозяйство в **пустую** базу. Никогда на сервере с реальными данными |
| `DEMO_LANGUAGE` | `ru` | Язык демо-данных: `ru` или `en` (клички, группы, корма, уведомления на английском) |
| `SECRET_KEY` | *пусто* | Если пусто, генерируется автоматически и хранится в томе `app_secrets` |
| `DB_PASSWORD` | `astra_db_password` | Пароль PostgreSQL. **Применяется только при первом создании базы**. Значение по умолчанию вызывает предупреждение при старте |
| `REDIS_PASSWORD` | `astra_redis_password` | Пароль Redis |
| `ALLOWED_HOSTS` | `localhost,127.0.0.1,web` | Имена и IP, по которым открывают сайт |
| `CSRF_TRUSTED_ORIGINS` | *пусто* | Нужно только за внешним прокси или балансировщиком: `https://farm.example.ru` |
| `WEB_BIND` | `0.0.0.0` в шаблоне, **`127.0.0.1` без `.env`** | Адрес, на котором открыт сайт: `0.0.0.0` — для всех компьютеров и телефонов сети фермы, `127.0.0.1` — только для этого компьютера. Демо без `.env` поэтому не видно из сети |
| `HTTP_PORT` / `HTTPS_PORT` | `80` / `443` | Порты nginx на хосте |
| `CERT_EXTRA_SAN` | *пусто* | Дополнительные имена в сертификате: `DNS:farm.local,IP:192.168.1.10` |
| `CELERY_CONCURRENCY` | `2` | Число процессов фонового воркера |
| `GUNICORN_WORKERS` | `4` | Число процессов веб-сервера. Каждый занимает 120-135 МиБ: держите `GUNICORN_WORKERS` × 135 МиБ не больше 70 % `WEB_MEMORY_LIMIT`, иначе при всплеске нагрузки контейнер упрётся в лимит и ответит 502 |
| `WEB_MEMORY_LIMIT` | `1g` | Предел памяти контейнера `web`. Для 8 воркеров — `1600m` |
| `EMAIL_BACKEND`, `EMAIL_*` | console | По умолчанию письма выводятся в лог; для реальной отправки укажите SMTP |
| `BACKUP_KEEP_DAYS` | `7` | Сколько дней хранить ежедневные бэкапы |
| `BACKUP_PASSPHRASE` | *пусто* | Пароль шифрования бэкапов (AES-256). **Храните отдельно от сервера** |
| `BASE_BACKUP_KEEP` | `2` | Сколько еженедельных базовых копий хранить |
| `WAL_ARCHIVE_DAYS` | `30` | Страховочный предел хранения WAL (обычно WAL удаляется по самой старой базовой копии) |
| `LOGIN_MAX_FAILURES` | `10` | Неудачных попыток входа до блокировки на 15 минут |
| `VETIS_ENV` | `mock` | `mock` — симулятор, `t2` — тестовый контур ВетИС, `prod` — боевой |
| `VETIS_BASE_URL` | T2 | Адрес сервиса ВетИС. **Не выводится из `VETIS_ENV`** — для `prod` укажите боевой адрес (иначе предупреждение `integration.W002`) |
| `HERRIOT_ENABLED` | `True` в шаблоне, **`False` без `.env`** | Главный выключатель отправки в ВетИС. При `False` события копятся в очереди и уходят после включения |
| `CAMERA_AGENT_TOKEN` | *пусто* | Секрет агента камер на другом компьютере (пусто — агент отключён). Остальные `CV_*` — [docs/CV.md](CV.md) |
| `TRAINER_MEMORY_LIMIT` | `6g` | Предел памяти контейнера обучения (профиль `training`) |
| `MQTT_ENABLED` | `False` | `True` — `/api/health/` проверяет брокер MQTT (профиль `iot`) |
| `MQTT_PASSWORD` | `astra_mqtt_password` | Пароль приложения в брокере MQTT. Значение по умолчанию вызывает предупреждение |

Секреты можно передавать файлами (Docker secrets): `DB_PASSWORD_FILE`, `REDIS_PASSWORD_FILE`, `BACKUP_PASSPHRASE_FILE`, `SECRET_KEY_FILE`, `MQTT_PASSWORD_FILE`, `CAMERA_AGENT_TOKEN_FILE`. После изменения `.env` пересоздайте контейнеры (данные не теряются): `docker compose up -d`.

## Эксплуатация: команды, бэкапы, развёртывание

Все команды выполняются из папки проекта. Порядок действий при сбоях — [RUNBOOK.md](RUNBOOK.md).

### Что запущено

| Сервис | Назначение |
|---|---|
| `nginx` | HTTPS, редирект с HTTP, статика, проксирование в Django. Файлы `/media/` — только после проверки прав (X-Accel-Redirect). Пока `web` перезапускается — страница «Сервис временно недоступен» |
| `web` | Django (gunicorn). При старте применяет миграции, собирает статику, печатает предупреждения конфигурации, при `DEMO_DATA=true` загружает демо в пустую базу |
| `celery-default` | Фоновые задачи (очереди `default`, `cv`, `cv_lab`): PDF, импорт, письма, бэкапы, ВетИС, инференс и метрики CV |
| `celery-beat` | Расписание (часовой пояс `Asia/Yekaterinburg`): бэкап в 02:00, базовая копия по воскресеньям в 03:00, проверка состояния каждые 15 минут, ВетИС, напоминания, справочники |
| `db` | PostgreSQL 17 с непрерывной архивацией WAL |
| `redis` | Брокер задач и кэш (с паролем) |
| `certs` | Одноразовый: создаёт самоподписанный сертификат в `nginx/certs/`, если его там нет |
| `celery-trainer` | Профиль `training`: обучение и дообучение моделей |
| `mosquitto`, `mqtt-consumer` | Профиль `iot`: брокер MQTT и приём телеметрии |
| `seaweedfs` | Профиль `storage`: S3-хранилище файлов |

Наружу открыты **только порты nginx** (80/443) и, в профиле `iot`, MQTT (1883 — только на `127.0.0.1` по умолчанию, 8883 — TLS по желанию). Данные — в томах Docker: `pg_data` (база), `pg_wal_archive` (WAL), `media_files` (файлы, PDF, датасеты и веса моделей), `backup_data` (бэкапы), `app_secrets` (ключи), `static_files`, `redis_data`, `mqtt_auth` и `mosquitto_data` (профиль `iot`).

### Повседневные команды

| Что | Команда |
|---|---|
| Логи (JSON, UTC) | `docker compose logs -f web`, `docker compose logs -f celery-default` |
| Остановить (данные сохраняются) / запустить | `docker compose down` / `docker compose up -d` |
| Обновить с бэкапом, CI-гейтом и откатом | `bash scripts/deploy.sh` (перед обновлением — [CHANGELOG.md](../CHANGELOG.md), «Действия при обновлении») |
| Обновить просто (без проверок) | `git pull`, затем `docker compose up -d --build` |
| Команда Django | `docker compose exec web python manage.py <команда>` |
| Консоль базы | `docker compose exec db psql -U farmuser farmdb` |
| Полный сброс (удаляет базу, файлы, бэкапы и ключи) | `docker compose down -v` |

| Команда `manage.py` | Что делает |
|---|---|
| `init_farm --name "ООО Ферма" --email admin@ferma.ru` | Создать хозяйство и его администратора; пароль спрашивается интерактивно |
| `seed_test_data` | Демо-данные (только при `DEBUG=True`; на сервере — `--allow-demo-passwords`) |
| `createsuperuser` | Суперпользователь для служебной `/admin/` (без хозяйства) |
| `set_maintenance --tenant <uuid>` / `--off` | Режим обслуживания хозяйства (запись запрещена) |
| `backup_now` / `backup_now --no-media` | Бэкап сейчас |
| `refresh_vetis_dictionaries` | Обновить справочники ВетИС |
| `vetis_retry --status dead_letter [--tenant <uuid>] [--dry-run]` | Вернуть проблемные события ВетИС в очередь |
| `issue_support_token --email help@vendor.ru --role support --tenant <uuid> [--hours 8] [--reason "..."]` | Временный токен поддержки (до 72 ч) |
| `revoke_token --jti <uuid> --type support` | Отозвать токен |
| `cv_hardware_report` | Оборудование и библиотеки для камер и CV |
| `camera_agent` | Агент камер на компьютере с камерами (`CAMERA_AGENT_TOKEN`) |
| `mosquitto_provision --tenant <uuid> --external-id <id> --print-password` | Учётная запись MQTT для датчика ([mosquitto/README.md](../mosquitto/README.md)) |
| `check --deploy` | Проверка конфигурации: пароли по умолчанию, демо-учётки, dev-значения, контур ВетИС |

### Бэкапы и восстановление

| Что | Когда | Где |
|---|---|---|
| Проверенный `pg_dump` + архив файлов | каждую ночь в 02:00, хранение `BACKUP_KEEP_DAYS` | том `backup_data`: `farmdb_*.dump`, `media_*.tar.gz` (`*.enc` при шифровании) |
| Базовая копия `pg_basebackup` | по воскресеньям в 03:00, хранение `BASE_BACKUP_KEEP` | `backup_data`: `base_*/` |
| WAL-архив | непрерывно | том `pg_wal_archive` |

Если бэкап не создался, архив WAL не пишется или копия устарела, администраторы получают уведомление «Проблема сервера АСТРА».

Бэкап вручную и список копий:

```bash
docker compose exec web python manage.py backup_now
```

```bash
docker compose exec web ls -lh /backups
```

**Копия на другой диск обязательна:** тома Docker лежат на том же диске, что и база. Скрипт копирует новые бэкапы, `.env`, сертификаты и ключи (настройте его в cron или Планировщике заданий Windows; носитель храните в безопасном месте — там пароли):

```bash
bash scripts/export_backups.sh /mnt/usb/astra-backups
```

**Восстановление из дампа.** Внимание: текущая база заменяется целиком. Скрипт сначала проверяет дамп (при ошибке база не трогается), затем делает страховочную копию текущей базы:

```bash
docker compose stop celery-default celery-beat
```

```bash
docker compose exec web bash scripts/restore.sh /backups/farmdb_YYYYMMDD_HHMMSS.dump --with-media /backups/media_YYYYMMDD_HHMMSS.tar.gz
```

```bash
docker compose restart web celery-default celery-beat
```

**Восстановление на момент времени** (например, на секунду до ошибочного массового удаления) — по базовой копии и WAL-архиву. Проверка без изменения рабочей базы и само восстановление:

```bash
bash scripts/pitr_restore.sh base_YYYYMMDD_HHMMSS --verify
```

```bash
bash scripts/pitr_restore.sh base_YYYYMMDD_HHMMSS --target-time "2026-11-12 14:30:00+03"
```

Подробная процедура — [RUNBOOK.md, раздел 2](RUNBOOK.md#2-восстановление-на-момент-времени-pitr). **Учения** (раз в месяц): восстановление во временную базу и сверка, результат PASS/FAIL:

```bash
docker compose exec web bash scripts/dr_drill.sh
```

### Развёртывание для реального хозяйства

1. **Создать `.env`** из шаблона и изменить:
   - `DEMO_DATA=false` (так в шаблоне). Не включайте демо-режим на сервере с реальными данными, даже временно;
   - `DB_PASSWORD`, `REDIS_PASSWORD` (и `MQTT_PASSWORD` при датчиках) — длинные случайные пароли, **до** первого запуска;
   - `ALLOWED_HOSTS` — доменное имя или IP сервера;
   - `EMAIL_*` — SMTP для писем (сброс пароля, уведомления);
   - `BACKUP_PASSPHRASE` — по желанию, пароль шифрования бэкапов (храните отдельно!).

   Не храните `.env` в синхронизируемых облачных папках (OneDrive, Dropbox).
2. **Запустить:** `docker compose up -d --build` (с нужными профилями: `--profile training`, `--profile iot`).
3. **Проверить конфигурацию** — предупреждений `monitoring.W*` быть не должно:
   ```bash
   docker compose exec web python manage.py check --deploy
   ```
4. **Создать хозяйство и администратора** (пароль спросит интерактивно):
   ```bash
   docker compose exec web python manage.py init_farm --name "ООО Ферма" --email admin@ferma.ru
   ```
   Остальных сотрудников администратор добавляет в меню «Управление → Пользователи». Сотрудник может подать заявку на `/accounts/register/`, которую одобряет администратор (регистрация открыта, только если на сервере одно хозяйство).
5. **Сделать первую базовую копию** (иначе восстановление на момент времени недоступно до воскресенья):
   ```bash
   docker compose exec web python manage.py shell -c "from apps.monitoring.tasks import weekly_base_backup; weekly_base_backup()"
   ```
6. **TLS-сертификат.** Положите `server.crt` (полная цепочка) и `server.key` в `nginx/certs/` (права `600` на ключ) и перезапустите nginx: `docker compose restart nginx`. С сертификатом от CA можно включить HSTS: `SECURE_HSTS_SECONDS=31536000`.
7. **Настроить копирование бэкапов** на другой носитель (`scripts/export_backups.sh`).
8. **Доступ из интернета** — только через VPN или с ограничением по IP: система рассчитана на локальную сеть хозяйства ([docs/SECURITY.md](SECURITY.md)).

Для реальной интеграции с ВетИС укажите `VETIS_ENV=t2` (тестовый контур) или `prod`, адрес `VETIS_BASE_URL` и реквизиты `VETIS_*` — [docs/INTEGRATION_VETIS.md](INTEGRATION_VETIS.md). Камеры и обучение моделей — [docs/CV.md](CV.md), датчики — [mosquitto/README.md](../mosquitto/README.md).

### Доступ с телефона в локальной сети (сканер бирок)

1. Узнайте IP компьютера: `ipconfig` на Windows, `ip a` на Linux. Например, `192.168.1.10`.
2. Добавьте в `.env` (`WEB_BIND=0.0.0.0` уже есть в шаблоне; без `.env` сайт открыт только на этом компьютере):
   ```
   WEB_BIND=0.0.0.0
   ALLOWED_HOSTS=localhost,127.0.0.1,web,192.168.1.10
   CERT_EXTRA_SAN=IP:192.168.1.10
   ```
3. Пересоздайте сертификат (Linux, macOS, Git Bash — `rm nginx/certs/server.*`; PowerShell — `del nginx\certs\server.*`) и контейнеры: `docker compose up -d`.
4. На телефоне откройте `https://192.168.1.10/m/scan/`. Камера в браузере работает только по HTTPS.

## Решение проблем

| Симптом | Причина и решение |
|---|---|
| `Bind for 0.0.0.0:80 failed: port is already allocated` | Порт занят (IIS, Skype, другой веб-сервер). Укажите в `.env` `HTTP_PORT=8080` и `HTTPS_PORT=8443`, выполните `docker compose up -d` и откройте **https://localhost:8443** напрямую |
| `env_file … required` или ошибка разбора `env_file` | Устаревший Docker Compose. Нужна версия 2.24+ (`docker compose version`) |
| Браузер: «Подключение не защищено» | Самоподписанный сертификат — нормально для локальной установки. Для сервера используйте настоящий сертификат |
| Сайт открывается на сервере, но не с другого компьютера или телефона | Без `.env` сайт опубликован только на `127.0.0.1`. Создайте `.env` из `.env.example` (там `WEB_BIND=0.0.0.0`) и выполните `docker compose up -d` |
| `400 Bad Request` при открытии по IP или домену | Имени нет в `ALLOWED_HOSTS`. Добавьте его в `.env` и выполните `docker compose up -d` |
| `403 CSRF verification failed` за внешним прокси | Добавьте адрес сайта в `CSRF_TRUSTED_ORIGINS` |
| «Сервис временно недоступен» | `web` перезапускается или обновляется. Если дольше пары минут — `docker compose logs --tail 100 web` |
| `web` долго в статусе `starting` | Применяются миграции и грузятся демо-данные (до 1–2 минут). Ход — `docker compose logs -f web` |
| `password authentication failed` после смены `DB_PASSWORD` | Пароль применяется только при создании тома. Верните прежний пароль или (с потерей всех данных) выполните `docker compose down -v` |
| PDF-отчёт «висит» в ожидании | Не работает фоновый воркер: `docker compose ps celery-default`, `docker compose logs celery-default` |
| Задача обучения не стартует | Не запущен `celery-trainer`: `docker compose --profile training up -d --build celery-trainer`; ход — `docker compose logs -f celery-trainer` |
| Датчик не может подключиться к брокеру | Учётная запись не выдана или брокер не перечитал файлы: `mosquitto_provision`, затем `docker compose --profile iot kill -s HUP mosquitto` ([mosquitto/README.md](../mosquitto/README.md)) |
| Вход заблокирован на 15 минут | Защита от перебора (`LOGIN_MAX_FAILURES` неудач подряд для пары IP + email). Подождите 15 минут |
| Health-check: `celery: error` | Воркер ещё стартует или упал: `docker compose logs celery-default` |
| Windows: `exec /entrypoint.sh: no such file or directory` | Скрипты получили окончания строк CRLF. Репозиторий хранит их в LF (`.gitattributes`); переклонируйте или выполните `git add --renormalize .` |
| Уведомление «Проблема сервера АСТРА» | Порядок действий по тексту уведомления — [docs/RUNBOOK.md](RUNBOOK.md) |
| Нужно начать с чистого листа | `docker compose down -v`, затем `docker compose up -d --build` (удаляет все данные) |
