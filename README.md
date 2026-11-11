# АСТРА — учёт сельскохозяйственных животных

[![CI](https://github.com/andreyandreyka56-cloud/Diplom_HMS/actions/workflows/ci.yml/badge.svg)](https://github.com/andreyandreyka56-cloud/Diplom_HMS/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.12-blue)
![Django](https://img.shields.io/badge/Django-5.2-green)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-17-336791)

АСТРА — веб-платформа учёта поголовья для фермерского хозяйства (дипломный проект). Она ведёт учёт мелкого рогатого скота (МРС), молочного и мясного крупного рогатого скота (КРС) и лошадей. Есть ветеринарный модуль, аналитика с PDF-отчётами, мобильный сканер бирок (PWA) и интеграция с ФГИС ВетИС (Хорриот).

Проект разворачивается **одной командой** на любом компьютере с Docker. Ключи и TLS-сертификат создаются автоматически.

---

## Содержание

1. [Возможности](#возможности)
2. [Быстрый старт](#быстрый-старт-5-минут)
3. [Первый вход и демо-пользователи](#первый-вход-и-демо-пользователи)
4. [Что запущено](#что-запущено)
5. [Настройка (.env)](#настройка-env)
6. [Повседневные операции](#повседневные-операции)
7. [Бэкапы и восстановление](#бэкапы-и-восстановление)
8. [Развёртывание для реального хозяйства](#развёртывание-для-реального-хозяйства)
9. [Локальная разработка](#локальная-разработка)
10. [Тесты и качество кода](#тесты-и-качество-кода)
11. [REST API](#rest-api)
12. [Структура проекта](#структура-проекта)
13. [Решение проблем](#решение-проблем)
14. [Документация](#документация)

---

## Возможности

| Область | Что умеет |
|---|---|
| **Поголовье** | Карточки животных, группы содержания, локации, породы, идентификаторы (бирка, RFID, УНСМ и др.), вложения (фото, документы) |
| **События** | Взвешивания, перемещения, выбраковка, ветеринарные действия, видовые события (окот, стрижка, надои, ковка и др.). События **неизменяемы**: ошибку исправляют коррекцией или отменой, история сохраняется полностью, состояние животного пересчитывается по цепочке событий |
| **Ветеринария** | Справочник препаратов со сроками ожидания, планы процедур, напоминания о просрочках |
| **Аналитика** | Дашборд, графики привесов и здоровья стада (Chart.js), PDF-карточка животного и PDF-отчёт по стаду |
| **Обмен данными** | Импорт и экспорт Excel; обмен с СЕЛЭКС (CSV в кодировке Windows-1251) |
| **Мобильный сканер** | PWA по адресу `/m/scan/`: поиск животного по бирке или RFID с телефона |
| **Камеры и CV** | Камеры USB, IP (RTSP), Intel RealSense, ZED 2i; подсчёт животных на проходе, обработка видео, оценка упитанности по изображению. Лаборатория CV: датасеты, разметка, метрики (mAP, PR-кривые, PDF), **обучение и дообучение** моделей YOLO в отдельном контейнере, выполнение моделей через ONNX Runtime — [docs/CV.md](docs/CV.md) |
| **Датчики IoT** | Приём телеметрии (весы, термометры, болюсы) по MQTT: брокер Mosquitto, учётная запись и ACL на каждое устройство, неизменяемые записи — [mosquitto/README.md](mosquitto/README.md) |
| **Кормление** | Склад кормов (партии, остатки, сроки годности, «корма на исходе»), рационы и их назначение группам, отчёт по кормлению |
| **Финансы** | Затраты и доходы хозяйства, себестоимость продукции, выгрузка CSV |
| **Госотчётность** | Выгрузки в государственные системы учёта животных стран СНГ (ВетИС — Россия, ИСЖ — Казахстан, АИС — Беларусь и др.): CSV, JSON, XML; журнал подачи |
| **ВетИС (Хорриот)** | Отправка событий через outbox, двухфазный протокол AMS (SOAP, WS-Security), справочники, сверка данных. Встроенный **симулятор** показывает интеграцию без реального доступа |
| **Безопасность** | 8 ролей (admin, owner, vet, zootech, accountant, viewer, support, temp_admin), изоляция данных хозяйств, журнал аудита, отзыв JWT-токенов, защита входа от перебора, CSP, файлы только после входа, HTTPS. Модель угроз — [docs/SECURITY.md](docs/SECURITY.md) |
| **Эксплуатация** | Health-check и уведомления админу о сбоях, ежедневный проверенный бэкап (`pg_dump` + файлы, по желанию с шифрованием), еженедельная базовая копия и WAL-архив для восстановления на момент времени (PITR), учения по восстановлению, обновление с откатом |

**Стек:** Python 3.12, Django 5.2, Django REST Framework, PostgreSQL 17, Redis 7, Celery 5.7 (worker + beat), gunicorn, nginx, WeasyPrint, Bootstrap 5; компьютерное зрение — OpenCV, ONNX Runtime, pycocotools (обучение — PyTorch и Ultralytics YOLO в отдельном образе); IoT — Eclipse Mosquitto, paho-mqtt.

---

## Быстрый старт (5 минут)

> ⚠️ Ниже — **демо-стенд** для знакомства. Он создаёт 5 пользователей с общеизвестным паролем `testpass123` (включая администратора). Для настоящих данных — раздел [Развёртывание для реального хозяйства](#развёртывание-для-реального-хозяйства).

### Что нужно

| Компонент | Версия | Где взять |
|---|---|---|
| **Docker Desktop** (Windows/macOS) или **Docker Engine + Compose plugin** (Linux) | Docker Compose **2.24+** | https://docs.docker.com/get-docker/ |
| **Git** | любая | https://git-scm.com/downloads |
| Свободные порты | **80** и **443** (можно поменять, см. ниже) | — |
| Ресурсы | ~2 ГБ RAM, ~3 ГБ диска | — |

Python, PostgreSQL и прочее ставить **не нужно**: всё работает в контейнерах.

Проверьте, что Docker запущен:

```bash
docker compose version
```

### Установка

**1. Клонируйте репозиторий** (репозиторий приватный, нужен доступ к GitHub-аккаунту):

```bash
git clone https://github.com/andreyandreyka56-cloud/Diplom_HMS.git
```

```bash
cd Diplom_HMS
```

**2. Создайте файл настроек из шаблона.**

Linux / macOS / Git Bash:

```bash
cp .env.example .env
```

Windows (PowerShell или cmd):

```powershell
copy .env.example .env
```

**3. Включите демо-данные:** откройте `.env` в любом редакторе и замените `DEMO_DATA=false` на `DEMO_DATA=true`. Остальное для показа можно не менять.

**4. Запустите:**

```bash
docker compose up -d --build
```

Первый запуск занимает 3–5 минут: собирается образ, применяются миграции, загружаются демо-данные. Следующие запуски проходят за секунды.

**5. Откройте https://localhost.**

Браузер предупредит о самоподписанном сертификате. Это нормально для локальной установки: нажмите «Дополнительно → Перейти на сайт».

### Проверка, что всё работает

```bash
docker compose ps
```

У сервисов `web`, `db`, `redis`, `nginx`, `celery-default` и `celery-beat` должен быть статус `Up (healthy)`. Сервис `certs` одноразовый: создаёт сертификат и завершается, это нормально.

```bash
curl -k https://localhost/api/health/
```

Ожидаемый ответ: `"status": "healthy"`, а также `db`, `redis` и `celery` со статусом `ok`.

> **Без `.env` тоже работает:** `docker compose up -d --build` поднимет пустую систему без демо-данных, с паролями БД и Redis по умолчанию и **выключенной** отправкой в ВетИС (`HERRIOT_ENABLED=False`: события учёта копятся в очереди и не теряются). Администратора создают командой `init_farm`, см. [Развёртывание](#развёртывание-для-реального-хозяйства).

---

## Первый вход и демо-пользователи

При `DEMO_DATA=true` в **пустую** базу загружается демо-хозяйство: 30 животных, группы, взвешивания, перемещения, ветеринарные действия и пользователи. Если в базе уже есть хозяйство, демо-данные не загружаются (в том числе не восстанавливаются удалённые демо-учётки).

| Email | Роль | Что может |
|---|---|---|
| `admin@astra.local` | Администратор | Всё: пользователи, настройки хозяйства, заявки на регистрацию |
| `vet@astra.local` | Ветеринар | Ветеринарные действия, препараты, планы процедур |
| `zootech@astra.local` | Зоотехник | Животные, группы, взвешивания, перемещения, импорт |
| `viewer@astra.local` | Наблюдатель | Только просмотр и выгрузки |
| `support@astra.local` | Поддержка | Состояние сервера, очередь ВетИС, журнал синхронизации (без данных о животных) |

Пароль у всех: **`testpass123`**. При каждом старте `web` в журнал выводится предупреждение `monitoring.W002`, пока демо-учётки активны.

Что посмотреть в первую очередь:

| Адрес | Что там |
|---|---|
| `/` | Дашборд хозяйства |
| `/animals/` | Реестр животных |
| `/analytics/` | Графики и PDF-отчёты |
| `/analytics/health/` | Дашборд здоровья стада |
| `/m/scan/` | Мобильный сканер бирок |
| `/sync/outbox/` | Обмен с ВетИС: очередь, проблемные события («Повторить»), конфликты сверки |
| `/sync/conflicts/` | Журнал конфликтов синхронизации (демо-записи из `seed_test_data`) |
| `/admin-panel/users/` | Управление пользователями (admin) |
| `/admin-panel/settings/` | Настройки и модули хозяйства (admin) |
| `/api/docs/` | Документация REST API (Swagger UI), после входа |
| `/admin/` | Служебная админка Django — только для суперпользователя (`createsuperuser`); администратор хозяйства работает в `/admin-panel/` |

---

## Что запущено

```
 браузер ──HTTPS──► nginx ──► web (Django + gunicorn) ──► PostgreSQL ──► WAL-архив
                     │  ▲           │                       ▲
                     │  └ X-Accel ─┘└──► Redis ◄── celery-default (фоновые задачи)
                     └── /static                ▲
                                         celery-beat (расписание)
```

| Сервис | Назначение |
|---|---|
| `nginx` | HTTPS, редирект с HTTP, статика, проксирование в Django. Файлы `/media/` отдаёт только после проверки прав в Django (X-Accel-Redirect). Пока `web` перезапускается — страница «Сервис временно недоступен» |
| `web` | Django-приложение (gunicorn). При старте применяет миграции, собирает статику, печатает предупреждения конфигурации и при `DEMO_DATA=true` загружает демо-данные в пустую базу |
| `celery-default` | Фоновые задачи: PDF, импорт, письма, бэкапы, отправка в ВетИС |
| `celery-beat` | Расписание (время — часовой пояс проекта `Asia/Yekaterinburg`): бэкап в 02:00, базовая копия по воскресеньям в 03:00, проверка состояния каждые 15 минут, отправка в ВетИС, напоминания, справочники |
| `db` | PostgreSQL 17 с непрерывной архивацией WAL |
| `redis` | Брокер задач и кэш (с паролем) |
| `certs` | Одноразовый: создаёт самоподписанный сертификат в `nginx/certs/`, если его там нет |

Необязательные сервисы включаются профилями compose:

| Профиль | Сервисы | Когда нужен |
|---|---|---|
| `training` | `celery-trainer` (образ `trainer`: PyTorch CPU + Ultralytics, лицензия AGPL-3.0) | обучение и дообучение моделей в лаборатории CV — [docs/CV.md](docs/CV.md) |
| `iot` | `mosquitto` (брокер MQTT), `mqtt-consumer` (приём телеметрии) | подключены датчики — [mosquitto/README.md](mosquitto/README.md) |
| `storage` | `seaweedfs` (S3-хранилище) | файлы во внешнем S3-хранилище |

```bash
docker compose --profile training --profile iot up -d --build
```

Наружу открыты **только порты nginx** (80/443). PostgreSQL и Redis доступны только внутри Docker-сети. Образы закреплены по digest, Python-зависимости — по хэшам (`requirements.lock`).

Данные хранятся в Docker-томах и переживают перезапуск и пересоздание контейнеров:

| Том | Что хранит |
|---|---|
| `pg_data` | база данных |
| `pg_wal_archive` | WAL-архив (для восстановления на момент времени) |
| `media_files` | загруженные файлы и PDF-отчёты |
| `backup_data` | бэкапы `pg_dump`, архивы файлов, базовые копии `base_*` |
| `app_secrets` | автоматически сгенерированные `SECRET_KEY` и ключ токенов поддержки |
| `static_files`, `redis_data` | статика, данные Redis |
| `mqtt_auth`, `mosquitto_data` | профиль `iot`: учётные записи и ACL брокера, сессии MQTT |

---

## Настройка (.env)

Полный список с комментариями — в [`.env.example`](.env.example). Основные параметры:

| Параметр | По умолчанию | Описание |
|---|---|---|
| `DEMO_DATA` | `false` | `true` — загрузить демо-хозяйство в **пустую** базу. Никогда на сервере с реальными данными |
| `SECRET_KEY` | *пусто* | Если пусто, генерируется автоматически и хранится в томе `app_secrets` |
| `DB_PASSWORD` | `astra_db_password` | Пароль PostgreSQL. **Применяется только при первом создании базы**. Значение по умолчанию вызывает предупреждение при старте |
| `REDIS_PASSWORD` | `astra_redis_password` | Пароль Redis |
| `ALLOWED_HOSTS` | `localhost,127.0.0.1,web` | Имена и IP, по которым открывают сайт |
| `CSRF_TRUSTED_ORIGINS` | *пусто* | Нужно только за внешним прокси или балансировщиком: `https://farm.example.ru` |
| `HTTP_PORT` / `HTTPS_PORT` | `80` / `443` | Порты nginx на хосте |
| `CERT_EXTRA_SAN` | *пусто* | Дополнительные имена в сертификате: `DNS:farm.local,IP:192.168.1.10` |
| `CELERY_CONCURRENCY` | `2` | Число процессов фонового воркера |
| `EMAIL_BACKEND`, `EMAIL_*` | console | По умолчанию письма выводятся в лог; для реальной отправки укажите SMTP |
| `BACKUP_KEEP_DAYS` | `7` | Сколько дней хранить ежедневные бэкапы |
| `BACKUP_PASSPHRASE` | *пусто* | Пароль шифрования бэкапов (AES-256). **Храните отдельно от сервера** |
| `BASE_BACKUP_KEEP` | `2` | Сколько еженедельных базовых копий хранить |
| `WAL_ARCHIVE_DAYS` | `30` | Страховочный предел хранения WAL (обычно WAL удаляется по самой старой базовой копии) |
| `LOGIN_MAX_FAILURES` | `10` | Неудачных попыток входа до блокировки на 15 минут |
| `VETIS_ENV` | `mock` | `mock` — симулятор, `t2` — тестовый контур ВетИС, `prod` — боевой |
| `VETIS_BASE_URL` | T2 | Адрес сервиса ВетИС. **Не выводится из `VETIS_ENV`** — для `prod` укажите боевой адрес (иначе предупреждение `integration.W002`) |
| `HERRIOT_ENABLED` | `True` в шаблоне, **`False` без `.env`** | Главный выключатель отправки в ВетИС. При `False` события копятся в очереди и уходят после включения |
| `CAMERA_AGENT_TOKEN` | *пусто* | Секрет агента камер на другом компьютере (пусто — агент отключён). Остальные `CV_*` — [docs/CV.md](docs/CV.md) |
| `TRAINER_MEMORY_LIMIT` | `6g` | Предел памяти контейнера обучения (профиль `training`) |
| `MQTT_ENABLED` | `False` | `True` — `/api/health/` проверяет брокер MQTT (профиль `iot`) |
| `MQTT_PASSWORD` | `astra_mqtt_password` | Пароль приложения в брокере MQTT. Значение по умолчанию вызывает предупреждение |

Секреты можно передавать файлами (Docker secrets): `DB_PASSWORD_FILE`, `REDIS_PASSWORD_FILE`, `BACKUP_PASSPHRASE_FILE`, `SECRET_KEY_FILE`, `MQTT_PASSWORD_FILE`, `CAMERA_AGENT_TOKEN_FILE`.

После изменения `.env` пересоздайте контейнеры (данные не теряются):

```bash
docker compose up -d
```

---

## Повседневные операции

Все команды выполняются из папки проекта. Порядок действий при сбоях — [docs/RUNBOOK.md](docs/RUNBOOK.md).

**Логи** (JSON, время в UTC):

```bash
docker compose logs -f web
```

```bash
docker compose logs -f celery-default
```

**Остановить** (данные сохраняются):

```bash
docker compose down
```

**Запустить снова:**

```bash
docker compose up -d
```

**Обновить до новой версии.** Перед обновлением прочитайте [CHANGELOG.md](CHANGELOG.md) — раздел «Действия при обновлении». Рекомендуемый способ — `deploy.sh`: делает страховочный бэкап, ставит только коммит с зелёным CI (нужен `gh auth login`), ждёт healthcheck и при неудаче откатывает код и образ:

```bash
bash scripts/deploy.sh
```

Простой способ (без проверок и отката):

```bash
git pull
```

```bash
docker compose up -d --build
```

Миграции базы применяются автоматически при старте `web`. Пока он перезапускается (до минуты), пользователи видят страницу «Сервис временно недоступен».

**Выполнить команду Django:**

```bash
docker compose exec web python manage.py <команда>
```

Полезные команды:

| Команда | Что делает |
|---|---|
| `init_farm --name "ООО Ферма" --email admin@ferma.ru` | Создать хозяйство (модуль МРС) и его администратора. Пароль спрашивается интерактивно и проверяется на сложность; `--password` допустим, но остаётся в истории shell |
| `seed_test_data` | Загрузить демо-данные (только при `DEBUG=True`; на сервере — `--allow-demo-passwords`) |
| `createsuperuser` | Суперпользователь для служебной `/admin/` (без хозяйства) |
| `set_maintenance --tenant <uuid>` / `--off` | Включить / выключить режим обслуживания хозяйства (запись запрещена). UUID — в выводе `init_farm` или в `/admin-panel/settings/` |
| `backup_now` / `backup_now --no-media` | Бэкап сейчас |
| `refresh_vetis_dictionaries` | Обновить справочники ВетИС |
| `vetis_retry --status dead_letter [--tenant <uuid>] [--dry-run]` | Вернуть проблемные события ВетИС в очередь |
| `issue_support_token --email help@vendor.ru --role support --tenant <uuid> [--hours 8] [--reason "..."]` | Выпустить временный токен поддержки (до 72 ч) |
| `revoke_token --jti <uuid> --type support` | Отозвать токен (jti — в выводе `issue_support_token`) |
| `check --deploy` | Проверка конфигурации (пароли по умолчанию, демо-учётки, dev-значения, контур ВетИС) |

**Консоль базы данных:**

```bash
docker compose exec db psql -U farmuser farmdb
```

**Полный сброс.** ⚠️ Удаляет базу, файлы, бэкапы и ключи без возможности восстановления:

```bash
docker compose down -v
```

---

## Бэкапы и восстановление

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

**Восстановление из дампа.** ⚠️ Текущая база заменяется целиком. Скрипт сначала проверяет дамп (при ошибке база не трогается), затем делает страховочную копию текущей базы:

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

Подробная процедура — [docs/RUNBOOK.md §2](docs/RUNBOOK.md#2-восстановление-на-момент-времени-pitr).

**Учения** (раз в месяц): восстановление во временную базу и сверка, результат PASS/FAIL, код выхода 1 при провале:

```bash
docker compose exec web bash scripts/dr_drill.sh
```

---

## Развёртывание для реального хозяйства

1. **Создать `.env`** из шаблона и изменить:
   - `DEMO_DATA=false` (так в шаблоне). Не включайте демо-режим на сервере с реальными данными, даже временно;
   - `DB_PASSWORD` и `REDIS_PASSWORD` — длинные случайные пароли (задаются **до** первого запуска);
   - `ALLOWED_HOSTS` — доменное имя или IP сервера;
   - `EMAIL_*` — SMTP для писем (сброс пароля, уведомления);
   - `BACKUP_PASSPHRASE` — по желанию, пароль шифрования бэкапов (храните отдельно!).

   Не храните `.env` в синхронизируемых облачных папках (OneDrive, Dropbox).
2. **Запустить:**
   ```bash
   docker compose up -d --build
   ```
3. **Проверить конфигурацию** — предупреждений `monitoring.W*` быть не должно:
   ```bash
   docker compose exec web python manage.py check --deploy
   ```
4. **Создать хозяйство и администратора** (пароль спросит интерактивно):
   ```bash
   docker compose exec web python manage.py init_farm --name "ООО Ферма" --email admin@ferma.ru
   ```
   Остальных сотрудников администратор добавляет в «Админ-панель → Пользователи». Сотрудник может подать заявку на `/accounts/register/`, которую одобряет администратор (регистрация открыта, только если на сервере одно хозяйство).
5. **Сделать первую базовую копию** (иначе восстановление на момент времени недоступно до воскресенья):
   ```bash
   docker compose exec web python manage.py shell -c "from apps.monitoring.tasks import weekly_base_backup; weekly_base_backup()"
   ```
6. **TLS-сертификат.** Положите `server.crt` (полная цепочка) и `server.key` в `nginx/certs/` (права `600` на ключ) и перезапустите nginx: `docker compose restart nginx`. Автогенерация не трогает существующие файлы. С сертификатом от CA можно включить HSTS: `SECURE_HSTS_SECONDS=31536000`.
7. **Настроить копирование бэкапов** на другой носитель (`scripts/export_backups.sh`, см. выше).
8. **Доступ из интернета** — только через VPN или с ограничением по IP: система рассчитана на работу в локальной сети хозяйства ([docs/SECURITY.md](docs/SECURITY.md)).

Для реальной интеграции с ВетИС укажите `VETIS_ENV=t2` (тестовый контур) или `prod`, адрес `VETIS_BASE_URL` и реквизиты `VETIS_*`, см. [docs/INTEGRATION_VETIS.md](docs/INTEGRATION_VETIS.md).

### Доступ с телефона в локальной сети (сканер бирок)

1. Узнайте IP компьютера: `ipconfig` на Windows, `ip a` на Linux. Например, `192.168.1.10`.
2. Добавьте в `.env`:
   ```
   ALLOWED_HOSTS=localhost,127.0.0.1,web,192.168.1.10
   CERT_EXTRA_SAN=IP:192.168.1.10
   ```
3. Пересоздайте сертификат и контейнеры. Linux, macOS или Git Bash:
   ```bash
   rm nginx/certs/server.*
   ```
   Windows PowerShell:
   ```powershell
   del nginx\certs\server.*
   ```
   Затем:
   ```bash
   docker compose up -d
   ```
4. На телефоне откройте `https://192.168.1.10/m/scan/`. Камера в браузере работает только по HTTPS.

---

## Локальная разработка

Приложение запускается из виртуального окружения Python, а PostgreSQL и Redis — в Docker (`docker-compose.dev.yml`, проект `astra-dev`, порты только на 127.0.0.1).

**Требования:** Python 3.12+, Docker.

```bash
cp .env.example .env
```

```bash
docker compose -f docker-compose.dev.yml up -d
```

```bash
python -m venv venv
```

Активация окружения на Windows:

```powershell
venv\Scripts\activate
```

На Linux и macOS:

```bash
source venv/bin/activate
```

Зависимости приложения и инструменты (pytest, ruff, mypy):

```bash
pip install -r requirements-dev.txt
```

```bash
python manage.py migrate
```

```bash
python manage.py seed_test_data
```

Сервер разработки (http://127.0.0.1:8000):

```bash
python manage.py runserver
```

Фоновые задачи (PDF, импорт, ВетИС) — в отдельном терминале. На Windows нужен `--pool=solo`:

```bash
celery -A config worker -l info -Q default --pool=solo
```

Планировщик (по желанию):

```bash
celery -A config beat -l info --scheduler django_celery_beat.schedulers:DatabaseScheduler
```

Особенности:

- Локально используются настройки `config.settings.dev`: DEBUG, HTTP, упрощённые пароли, письма в консоль (SMTP из `.env` игнорируется), читаемые логи.
- **PDF на Windows без Docker не генерируется:** WeasyPrint требует библиотеки GTK. Установите [GTK runtime](https://github.com/tschoonj/GTK-for-Windows-Runtime-Environment-Installer) или проверяйте PDF в Docker-стеке.

### Зависимости

Прямые зависимости — `requirements.txt`, точные версии всех пакетов с хэшами — `requirements.lock` (по нему собирается образ). После изменения `requirements.txt` пересоздайте lock-файл (выполняется в Linux-контейнере):

```bash
bash scripts/lock-requirements.sh
```

Образы Docker закреплены по digest в `docker-compose.yml` и `Dockerfile`; обновление — `bash scripts/update-image-pins.sh`.

---

## Тесты и качество кода

Тесты требуют PostgreSQL и Redis (как в production; SQLite не используется). Запустите инфраструктуру из `docker-compose.dev.yml`, затем:

Все тесты (около 600, примерно 40 секунд):

```bash
pytest
```

С покрытием (в CI порог 80 %):

```bash
pytest --cov=apps
```

Линтер и типы:

```bash
ruff check .
```

```bash
mypy apps config
```

Модели и миграции не разошлись:

```bash
python manage.py makemigrations --check --dry-run
```

После изменения API обновите схему (тест проверяет её актуальность):

```bash
python manage.py spectacular --file docs/openapi.yaml
```

Тесты подключаются к базе с учётными данными из `.env` (`DB_USER`, `DB_PASSWORD`). Их можно переопределить через `TEST_DB_HOST`, `TEST_DB_USER`, `TEST_DB_PASSWORD`, `TEST_REDIS_URL` (кэш) и `TEST_BROKER_URL` (брокер, отдельная база Redis).

**Нагрузочный сценарий** (вручную или по ночам, против поднятого стека; бюджет p95 < 500 мс и 0 ошибок 5xx, код выхода 1 при нарушении):

```bash
pip install locust==2.32.4
```

```bash
locust -f loadtests/locustfile.py --host https://localhost --headless -u 20 -r 5 -t 2m
```

**CI** (GitHub Actions, [`.github/workflows/ci.yml`](.github/workflows/ci.yml)) на каждый push проверяет:

- **test:** ruff, mypy, миграции, `check --deploy`, pytest с покрытием на PostgreSQL 17 и Redis 7;
- **infra:** `docker compose config`, закрепление образов по digest, актуальность `requirements.lock`, ShellCheck, Hadolint;
- **stack-smoke:** стек поднимается «как у пользователя», health, закрытые файлы, бэкап, DR-drill, заголовки безопасности, страница обслуживания, PITR `--verify`;
- **security-scan:** Trivy (зависимости, образ приложения, сторонние образы; CRITICAL/HIGH).

---

## REST API

Базовый путь — `/api/`. Полная схема — **`/api/docs/`** (Swagger UI) и `/api/schema/` после входа, а также файл [docs/openapi.yaml](docs/openapi.yaml).

Получение токена (access живёт 8 ч, refresh — 7 дней):

```bash
curl -k -X POST https://localhost/api/auth/login/ -H "Content-Type: application/json" -d '{"email": "admin@astra.local", "password": "testpass123"}'
```

Ответ содержит `access` и `refresh`. Дальше токен передаётся в заголовке:

```bash
curl -k https://localhost/api/animals/ -H "Authorization: Bearer <access>"
```

Выход отзывает и refresh, и текущий access: `POST auth/logout/` с телом `{"refresh": "..."}`.

| Ресурс | Эндпоинты |
|---|---|
| Аутентификация | `auth/login/`, `auth/refresh/`, `auth/logout/`, `auth/me/` |
| Справочники | `species/`, `breeds/`, `locations/`, `groups/` |
| Животные | `animals/` (+ `{id}/history/`, `{id}/attachments/`), `identifiers/`, `attachments/` |
| События | `weighings/`, `transfers/`, `cullings/`, `vet-actions/` (+ `{id}/correct/`, `{id}/cancel/`; `?all=true` — с заменёнными) |
| Ветеринария | `vet-drugs/`, `vet-schedules/` |
| Интеграция | `outbox/`, `sync-logs/`, `sync-conflicts/` |
| Лицензия | `license/`, `license/features/` |
| Прочее | `users/`, `audit-log/`, `tenant/`, `notifications/`, `notification-rules/`, `analytics/herd/`, `analytics/weights/`, `analytics/events/`, `analytics/groups/` |
| Мониторинг | `health/` (без входа: БД, Redis, Celery), `livez/` |

Изменить или удалить событие нельзя — только коррекция (`POST …/{id}/correct/` с исправленными полями) и отмена (`POST …/{id}/cancel/` с `reason_code`).

**Ошибки:** `{"detail": "..."}` или `{"поле": ["..."]}`.

| Код | Когда |
|---|---|
| 400 | ошибка данных (в т.ч. неверный UUID в фильтре, повторная коррекция) |
| 401 | нет или отозван токен |
| 403 | недостаточно прав роли |
| 404 | объект не найден или принадлежит другому хозяйству |
| 405 | метод запрещён (изменение/удаление события) |
| 429 | превышен лимит: 30 запросов/мин без входа, 300/мин на пользователя; блокировка входа после `LOGIN_MAX_FAILURES` неудач |
| 503 | хозяйство в режиме обслуживания (запись запрещена) |

---

## Структура проекта

```
├── apps/
│   ├── accounts/          # пользователи, хозяйства (tenant), роли (RBAC), регистрация, аудит, защита входа
│   ├── core/              # животные, группы, породы, идентификаторы, вложения, импорт/экспорт, PWA
│   ├── events/            # неизменяемые события: взвешивания, перемещения, выбраковка
│   ├── veterinary/        # ветеринарные действия, препараты, планы
│   ├── analytics/         # дашборды, графики, PDF-отчёты (WeasyPrint)
│   ├── notifications/     # уведомления и email
│   ├── integration/       # ВетИС: outbox, транспорт (SOAP/mock), операции, справочники, сверка
│   ├── licensing/         # лицензии, функции тарифа, support-токены
│   ├── monitoring/        # health-check, бэкапы, базовые копии, проверки сервера
│   ├── cameras/           # камеры: адаптеры (USB, RTSP, RealSense, ZED 2i), запись, агент камер
│   ├── cv/                # подсчёт поголовья, обработка видео, оценка состояния, реестр моделей (ONNX)
│   ├── cv_lab/            # лаборатория CV: датасеты, разметка, метрики, обучение и дообучение YOLO
│   ├── iot/               # устройства IoT, телеметрия, MQTT-консьюмер, учётные записи брокера
│   ├── feed/              # склад кормов
│   ├── rations/           # рационы и назначения
│   ├── finance/           # затраты, доходы, себестоимость
│   ├── cis/               # выгрузки в гос-системы стран СНГ, страновые профили
│   └── species_*/         # видовые модули: МРС, КРС молочный/мясной, лошади
├── config/
│   ├── settings/          # base / dev / prod / test
│   ├── celery.py          # приложение Celery (расписание — settings.CELERY_BEAT_SCHEDULE)
│   ├── gunicorn_conf.py
│   └── urls.py
├── templates/             # HTML-шаблоны (Bootstrap 5)
├── static/                # PWA, вендорные JS/CSS (без CDN)
├── nginx/                 # reverse proxy + TLS, страница обслуживания
├── postgres/              # postgresql.conf, pg_hba.conf, архивация WAL
├── seaweedfs/             # S3-хранилище (профиль storage, необязательно)
├── mosquitto/             # брокер MQTT (профиль iot): конфигурация, запуск, инструкция
├── models/               # манифест предобученных моделей (веса скачиваются отдельно)
├── scripts/               # entrypoint, сертификаты, бэкапы, PITR, DR-drill, deploy, lock-файлы
├── loadtests/             # нагрузочный сценарий Locust
├── docs/                  # архитектура, безопасность, ВетИС, регламент, OpenAPI
├── .github/workflows/     # CI
├── conftest.py            # общие фикстуры тестов
├── Dockerfile
├── docker-compose.yml     # production-стек
├── docker-compose.dev.yml # PostgreSQL + Redis для локальной разработки
├── .env.example           # шаблон конфигурации
├── CHANGELOG.md
├── requirements.txt / requirements.lock / requirements-dev.txt
├── requirements-training.txt / requirements-training.lock  # только образ trainer
└── pyproject.toml         # pytest, ruff, mypy
```

---

## Решение проблем

| Симптом | Причина и решение |
|---|---|
| `Bind for 0.0.0.0:80 failed: port is already allocated` | Порт занят (IIS, Skype, другой веб-сервер). Укажите в `.env` `HTTP_PORT=8080` и `HTTPS_PORT=8443`, выполните `docker compose up -d` и откройте **https://localhost:8443** напрямую: редирект с HTTP ведёт на стандартный порт 443 |
| `env_file … required` или ошибка разбора `env_file` | Устаревший Docker Compose. Нужна версия 2.24+ (`docker compose version`); обновите Docker Desktop |
| Браузер: «Подключение не защищено» | Самоподписанный сертификат, это нормально для локальной установки. Для сервера используйте настоящий сертификат |
| `400 Bad Request` при открытии по IP или домену | Имени нет в `ALLOWED_HOSTS`. Добавьте его в `.env` и выполните `docker compose up -d` |
| `403 CSRF verification failed` за внешним прокси | Добавьте адрес сайта в `CSRF_TRUSTED_ORIGINS` (например, `https://farm.example.ru`) |
| «Сервис временно недоступен» | `web` перезапускается или обновляется. Если дольше пары минут — `docker compose logs --tail 100 web` |
| `web` долго в статусе `starting` | Применяются миграции и грузятся демо-данные (до 1–2 минут). Ход — `docker compose logs -f web` |
| `password authentication failed` после смены `DB_PASSWORD` | Пароль применяется только при создании тома. Верните прежний пароль или (⚠️ с потерей данных) выполните `docker compose down -v` |
| PDF-отчёт «висит» в ожидании | Не работает фоновый воркер: `docker compose ps celery-default`, `docker compose logs celery-default` |
| Вход заблокирован на 15 минут | Защита от перебора (`LOGIN_MAX_FAILURES` неудач подряд для пары IP + email). Подождите 15 минут |
| Health-check: `celery: error` | Воркер ещё стартует или упал. Смотрите `docker compose logs celery-default` |
| Windows: `exec /entrypoint.sh: no such file or directory` | Скрипты получили окончания строк CRLF. Репозиторий хранит их в LF (`.gitattributes`); переклонируйте или выполните `git add --renormalize .` |
| Уведомление «Проблема сервера АСТРА» | Порядок действий по тексту уведомления — [docs/RUNBOOK.md](docs/RUNBOOK.md) |
| Нужно начать с чистого листа | `docker compose down -v`, затем `docker compose up -d --build` (⚠️ удалит все данные) |

---

## Документация

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — архитектура «как построено»: компоненты, события и цепочки коррекций, роли и права, изоляция хозяйств, ВетИС, ключевые решения
- [docs/ARCHITECTURE_v4.5.md](docs/ARCHITECTURE_v4.5.md) — исходный проектный документ (целевая архитектура, экономика, план фаз)
- [docs/SECURITY.md](docs/SECURITY.md) — модель угроз и принятые риски
- [docs/INTEGRATION_VETIS.md](docs/INTEGRATION_VETIS.md) — интеграция с ВетИС (Хорриот): протокол, настройка, симулятор, эксплуатация
- [docs/CV.md](docs/CV.md) — камеры и компьютерное зрение: подсчёт, лаборатория, обучение и дообучение, лицензии
- [mosquitto/README.md](mosquitto/README.md) — датчики IoT: брокер MQTT, подключение устройств, TLS
- [docs/RUNBOOK.md](docs/RUNBOOK.md) — регламент эксплуатации: инциденты, PITR, обновление
- [docs/openapi.yaml](docs/openapi.yaml) — схема REST API
- [CHANGELOG.md](CHANGELOG.md) — изменения и действия при обновлении
- [docs/REVIEW_REPORT_2026-11.md](docs/REVIEW_REPORT_2026-11.md) — отчёт первого аудита; полное ревью и статус находок — `.full-review/`
