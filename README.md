# АСТРА — учёт сельскохозяйственных животных

[![CI](https://github.com/andreyandreyka56-cloud/Diplom_HMS/actions/workflows/ci.yml/badge.svg)](https://github.com/andreyandreyka56-cloud/Diplom_HMS/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.12-blue)
![Django](https://img.shields.io/badge/Django-5.2-green)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-17-336791)

АСТРА — веб-платформа учёта поголовья для фермерского хозяйства (дипломный проект). Она ведёт учёт мелкого рогатого скота (МРС), молочного и мясного крупного рогатого скота (КРС) и лошадей. Есть ветеринарный модуль, аналитика с PDF-отчётами, мобильный сканер бирок (PWA) и интеграция с ФГИС ВетИС (Хорриот).

Проект разворачивается **одной командой** на любом компьютере с Docker. Пароли, ключи и TLS-сертификат создаются автоматически.

---

## Содержание

1. [Возможности](#возможности)
2. [Быстрый старт](#быстрый-старт-5-минут)
3. [Первый вход и демо-пользователи](#первый-вход-и-демо-пользователи)
4. [Что запущено](#что-запущено)
5. [Настройка (.env)](#настройка-env)
6. [Повседневные операции](#повседневные-операции)
7. [Развёртывание для реального хозяйства](#развёртывание-для-реального-хозяйства)
8. [Локальная разработка](#локальная-разработка)
9. [Тесты и качество кода](#тесты-и-качество-кода)
10. [REST API](#rest-api)
11. [Структура проекта](#структура-проекта)
12. [Решение проблем](#решение-проблем)
13. [Документация](#документация)

---

## Возможности

| Область | Что умеет |
|---|---|
| **Поголовье** | Карточки животных, группы содержания, локации, породы, идентификаторы (бирка, RFID, УНСМ и др.), вложения (фото, документы) |
| **События** | Взвешивания, перемещения, выбраковка, ветеринарные действия. События **неизменяемы**: ошибку исправляют коррекцией или отменой, история сохраняется полностью, текущее состояние животного пересчитывается по цепочке событий |
| **Ветеринария** | Справочник препаратов со сроками ожидания, планы процедур, напоминания о просрочках |
| **Аналитика** | Дашборд, графики привесов и здоровья стада (Chart.js), PDF-карточка животного и PDF-отчёт по стаду |
| **Обмен данными** | Импорт и экспорт Excel; обмен с СЕЛЭКС (CSV в кодировке Windows-1251) |
| **Мобильный сканер** | PWA по адресу `/m/scan/`: поиск животного по бирке или RFID с телефона |
| **ВетИС (Хорриот)** | Отправка событий через outbox, двухфазный AMS-протокол, WS-Security, справочники Цербера, сверка данных (reconciliation). Встроенный **симулятор** позволяет показать интеграцию без реального доступа |
| **Безопасность** | 6 ролей (admin, vet, zootech, viewer, support, temp_admin), изоляция данных хозяйств, журнал аудита, отзыв JWT-токенов, HTTPS |
| **Эксплуатация** | Health-check, ежедневный `pg_dump`, WAL-архив, скрипт учений по восстановлению (DR-drill) |

**Стек:** Python 3.12, Django 5.2, Django REST Framework, PostgreSQL 17, Redis 7, Celery 5 (worker + beat), gunicorn, nginx, WeasyPrint, Bootstrap 5.

---

## Быстрый старт (5 минут)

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

**2. Создайте файл настроек из шаблона.** В шаблоне включены демо-данные, остальное можно не менять.

Linux / macOS / Git Bash:

```bash
cp .env.example .env
```

Windows (PowerShell или cmd):

```powershell
copy .env.example .env
```

**3. Запустите:**

```bash
docker compose up -d --build
```

Первый запуск занимает 3–5 минут: собирается образ, применяются миграции, загружаются демо-данные. Следующие запуски проходят за секунды.

**4. Откройте https://localhost.**

Браузер предупредит о самоподписанном сертификате. Это нормально для локальной установки: нажмите «Дополнительно → Перейти на сайт».

### Проверка, что всё работает

```bash
docker compose ps
```

У всех сервисов должен быть статус `Up`, у `web`, `db` и `redis` — `(healthy)`. Сервис `certs` одноразовый: создаёт сертификат и завершается, это нормально.

```bash
curl -k https://localhost/api/health/
```

Ожидаемый ответ: `"status": "healthy"`, а также `db`, `redis` и `celery` со статусом `ok`.

> **Без `.env` тоже работает.** `docker compose up -d --build` в свежем клоне поднимет пустую систему без демо-данных. Администратора тогда создают командой `init_farm`, см. [Развёртывание для реального хозяйства](#развёртывание-для-реального-хозяйства).

---

## Первый вход и демо-пользователи

При `DEMO_DATA=true` (значение по умолчанию в `.env.example`) создаётся демо-хозяйство: 30 животных, группы, взвешивания, перемещения, ветеринарные действия и пользователи.

| Email | Роль | Что может |
|---|---|---|
| `admin@astra.local` | Администратор | Всё: пользователи, настройки хозяйства, заявки на регистрацию |
| `vet@astra.local` | Ветеринар | Ветеринарные действия, препараты, планы процедур |
| `zootech@astra.local` | Зоотехник | Животные, группы, взвешивания, перемещения, импорт |
| `viewer@astra.local` | Наблюдатель | Только просмотр |

Пароль у всех: **`testpass123`**.

> ⚠️ Демо-пароли известны всем. Для реального использования выключите `DEMO_DATA`, см. [раздел о развёртывании](#развёртывание-для-реального-хозяйства).

Что посмотреть в первую очередь:

| Адрес | Что там |
|---|---|
| `/` | Дашборд хозяйства |
| `/animals/` | Реестр животных |
| `/analytics/` | Графики и PDF-отчёты |
| `/m/scan/` | Мобильный сканер бирок |
| `/analytics/health/` | Дашборд здоровья стада |
| `/sync/conflicts/` | Конфликты синхронизации с ВетИС |
| `/admin-panel/users/` | Управление пользователями (только admin) |
| `/admin/` | Стандартная админка Django (admin) |

---

## Что запущено

```
 браузер ──HTTPS──► nginx ──► web (Django + gunicorn) ──► PostgreSQL
                     │              │                       ▲
                     │              └──► Redis ◄── celery-default (фоновые задачи)
                     └── /static, /media             ▲
                                              celery-beat (расписание)
```

| Сервис | Назначение |
|---|---|
| `nginx` | HTTPS, редирект с HTTP, раздача статики и файлов, проксирование в Django |
| `web` | Django-приложение (gunicorn). При старте применяет миграции, собирает статику и при `DEMO_DATA=true` загружает демо-данные |
| `celery-default` | Фоновые задачи: PDF, импорт Excel, письма, бэкапы, отправка в ВетИС |
| `celery-beat` | Расписание: бэкап в 02:00, повторная отправка в ВетИС, напоминания, обновление справочников |
| `db` | PostgreSQL 17 (WAL-архив включён) |
| `redis` | Брокер задач и кэш |
| `certs` | Одноразовый: создаёт самоподписанный сертификат в `nginx/certs/`, если его там нет |

Наружу открыты **только порты nginx** (80/443). PostgreSQL и Redis доступны только внутри Docker-сети.

Данные хранятся в Docker-томах и переживают перезапуск и пересоздание контейнеров:

| Том | Что хранит |
|---|---|
| `pg_data` | база данных |
| `pg_wal_archive` | WAL-архив |
| `media_files` | загруженные файлы и PDF-отчёты |
| `backup_data` | бэкапы `pg_dump` |
| `app_secrets` | автоматически сгенерированный `SECRET_KEY` |
| `static_files`, `redis_data` | статика, данные Redis |

---

## Настройка (.env)

Один файл `.env` подходит и для Docker, и для локальной разработки. Полный список с комментариями — в [`.env.example`](.env.example). Основные параметры:

| Параметр | По умолчанию | Описание |
|---|---|---|
| `DEMO_DATA` | `true` (в шаблоне) | Загружать демо-хозяйство при старте. Повторный запуск ничего не дублирует |
| `SECRET_KEY` | *пусто* | Если пусто, генерируется автоматически и хранится в томе `app_secrets` |
| `DB_PASSWORD` | `astra_db_password` | Пароль PostgreSQL. **Применяется только при первом создании базы** |
| `ALLOWED_HOSTS` | `localhost,127.0.0.1,web` | Имена и IP, по которым открывают сайт |
| `CSRF_TRUSTED_ORIGINS` | *пусто* | Нужно только за внешним прокси или балансировщиком: `https://farm.example.ru` |
| `HTTP_PORT` / `HTTPS_PORT` | `80` / `443` | Порты nginx на хосте |
| `CERT_EXTRA_SAN` | *пусто* | Дополнительные имена в сертификате: `DNS:farm.local,IP:192.168.1.10` |
| `CELERY_CONCURRENCY` | `2` | Число процессов фонового воркера |
| `EMAIL_BACKEND` | console | По умолчанию письма выводятся в лог; для реальной отправки укажите SMTP |
| `VETIS_ENV` | `mock` | `mock` — симулятор, `t2` — тестовый контур ВетИС, `prod` — боевой |
| `HERRIOT_ENABLED` | `True` | Отправлять ли события учёта в ВетИС |

После изменения `.env` пересоздайте контейнеры (данные не теряются):

```bash
docker compose up -d
```

---

## Повседневные операции

Все команды выполняются из папки проекта.

**Логи:**

```bash
docker compose logs -f web
```

Логи фонового воркера (здесь же видны письма в режиме console):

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

**Обновить до новой версии из GitHub:**

```bash
git pull
```

```bash
docker compose up -d --build
```

Миграции базы применяются автоматически при старте.

**Выполнить команду Django:**

```bash
docker compose exec web python manage.py <команда>
```

Полезные команды:

| Команда | Что делает |
|---|---|
| `init_farm --name "..." --email ... --password ...` | Создать хозяйство и его администратора |
| `seed_test_data` / `seed_test_data --flush` | Загрузить или пересоздать демо-данные |
| `createsuperuser` | Суперпользователь для `/admin/` |
| `set_maintenance --tenant <uuid> …` | Режим обслуживания хозяйства |
| `refresh_vetis_dictionaries` | Обновить справочники ВетИС |
| `issue_support_token` / `revoke_token` | Выпустить или отозвать токен поддержки |

**Консоль базы данных:**

```bash
docker compose exec db psql -U farmuser farmdb
```

**Бэкапы.** Автоматический бэкап делается каждую ночь в 02:00 в том `backup_data`; файлы старше 7 дней удаляются.

Бэкап вручную:

```bash
docker compose exec web bash scripts/backup.sh
```

Список бэкапов:

```bash
docker compose exec web ls -lh /backups
```

Восстановление (база будет перезаписана, скрипт спросит подтверждение):

```bash
docker compose exec web bash scripts/restore.sh /backups/farmdb_YYYYMMDD_HHMMSS.dump
```

Скопировать бэкап на хост:

```bash
docker compose cp web:/backups/farmdb_YYYYMMDD_HHMMSS.dump .
```

Учения по восстановлению: бэкап, восстановление во временную базу, сверка, результат PASS или FAIL.

```bash
docker compose exec web bash scripts/dr_drill.sh
```

**Полный сброс.** ⚠️ Удаляет базу, файлы и бэкапы без возможности восстановления.

```bash
docker compose down -v
```

---

## Развёртывание для реального хозяйства

Демо-режим удобен для показа, но для настоящих данных нужно:

1. **Создать `.env`** из шаблона и изменить:
   - `DEMO_DATA=false`;
   - `DB_PASSWORD` — длинный случайный пароль (задаётся **до** первого запуска);
   - `ALLOWED_HOSTS` — доменное имя или IP сервера;
   - `EMAIL_*` — SMTP для уведомлений.
2. **Запустить:**
   ```bash
   docker compose up -d --build
   ```
3. **Создать хозяйство и администратора:**
   ```bash
   docker compose exec web python manage.py init_farm --name "ООО Ферма" --email admin@ferma.ru --password "надёжный-пароль"
   ```
   Остальных сотрудников администратор добавляет в веб-интерфейсе: «Админ-панель → Пользователи». Сотрудник также может подать заявку на `/accounts/register/`, которую одобряет администратор.
4. **TLS-сертификат.** Положите `server.crt` (полная цепочка) и `server.key` в `nginx/certs/` и перезапустите nginx:
   ```bash
   docker compose restart nginx
   ```
   Если файлы уже есть, автогенерация их не трогает.
5. **Закрепить версии образов** (по желанию):
   ```bash
   bash scripts/lock-images.sh
   ```
   Затем запуск:
   ```bash
   docker compose --env-file .env --env-file .env.images up -d
   ```
6. **Регулярно копировать бэкапы** из тома `backup_data` на внешний носитель.

Для реальной интеграции с ВетИС укажите `VETIS_ENV=t2` (тестовый контур) или `prod` и реквизиты `VETIS_*`, см. [docs/INTEGRATION_VETIS.md](docs/INTEGRATION_VETIS.md).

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

Приложение запускается из виртуального окружения Python, а PostgreSQL и Redis — в Docker.

**Требования:** Python 3.12+, Docker.

```bash
cp .env.example .env
```

PostgreSQL и Redis (только на 127.0.0.1):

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

```bash
pip install -r requirements.txt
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

- Локально используются настройки `config.settings.dev` (DEBUG, HTTP, упрощённые пароли).
- **PDF на Windows без Docker не генерируется:** WeasyPrint требует библиотеки GTK. Установите [GTK runtime](https://github.com/tschoonj/GTK-for-Windows-Runtime-Environment-Installer) или проверяйте PDF в Docker-стеке.
- Если нужен Docker-стек без пересборки при каждом изменении кода, удобнее работать локально, а Docker использовать для финальной проверки.

---

## Тесты и качество кода

Тесты требуют PostgreSQL и Redis: SQLite не используется намеренно, чтобы тестировать на той же СУБД, что и в production. Запустите инфраструктуру из `docker-compose.dev.yml` (см. выше), затем:

Все тесты (около 320, примерно 30 секунд):

```bash
pytest
```

Один модуль:

```bash
pytest apps/core
```

Линтер:

```bash
ruff check .
```

Проверка, что модели и миграции не разошлись:

```bash
python manage.py makemigrations --check --dry-run
```

Тесты подключаются к базе с учётными данными из `.env` (`DB_USER`, `DB_PASSWORD`). Их можно переопределить через `TEST_DB_HOST`, `TEST_DB_USER`, `TEST_DB_PASSWORD` и `TEST_REDIS_URL`.

**CI** (GitHub Actions, [`.github/workflows/ci.yml`](.github/workflows/ci.yml)) на каждый push проверяет:

- `ruff`;
- миграции;
- `pytest` на PostgreSQL 17 и Redis 7;
- сканирование уязвимостей Trivy (зависимости и Docker-образ, уровни CRITICAL/HIGH).

---

## REST API

Базовый путь — `/api/`. Аутентификация через JWT.

Получение токена:

```bash
curl -k -X POST https://localhost/api/auth/login/ -H "Content-Type: application/json" -d '{"email": "admin@astra.local", "password": "testpass123"}'
```

Ответ содержит `access` и `refresh`. Дальше токен передаётся в заголовке:

```bash
curl -k https://localhost/api/animals/ -H "Authorization: Bearer <access>"
```

| Ресурс | Эндпоинты |
|---|---|
| Аутентификация | `auth/login/`, `auth/refresh/`, `auth/logout/` (отзыв токена), `auth/me/` |
| Справочники | `species/`, `breeds/`, `locations/`, `groups/` |
| Животные | `animals/`, `identifiers/`, `attachments/` |
| События | `weighings/`, `transfers/`, `cullings/`, `vet-actions/` (+ `…/{id}/correct/`, `…/{id}/cancel/`) |
| Ветеринария | `vet-drugs/`, `vet-schedules/` |
| Интеграция | `outbox/`, `sync-logs/`, `sync-conflicts/` |
| Прочее | `users/`, `audit-log/`, `tenant/`, `notifications/`, `notification-rules/`, `analytics/…` |
| Мониторинг | `health/` (БД, Redis, Celery), `livez/` |

Изменить или удалить событие через API нельзя: допускаются только коррекция и отмена.

---

## Структура проекта

```
├── apps/
│   ├── accounts/          # пользователи, хозяйства (tenant), роли, регистрация, аудит
│   ├── core/              # животные, группы, породы, идентификаторы, импорт/экспорт, PWA
│   ├── events/            # неизменяемые события: взвешивания, перемещения, выбраковка
│   ├── veterinary/        # ветеринарные действия, препараты, планы
│   ├── analytics/         # дашборды, графики, PDF-отчёты (WeasyPrint)
│   ├── notifications/     # уведомления и email
│   ├── integration/       # ВетИС: outbox, транспорт (SOAP/mock), мапперы, справочники, сверка
│   ├── licensing/         # лицензии, feature-gating, support-токены
│   ├── monitoring/        # health-check, бэкапы
│   └── species_*/         # видовые модули: МРС, КРС молочный/мясной, лошади
├── config/
│   ├── settings/          # base / dev / prod / test
│   ├── celery.py          # Celery + расписание
│   └── urls.py
├── templates/             # HTML-шаблоны (Bootstrap 5)
├── static/                # PWA: manifest, service worker, иконки
├── nginx/nginx.conf       # reverse proxy + TLS
├── postgres/              # конфигурация PostgreSQL (WAL-архив)
├── scripts/               # entrypoint, сертификаты, backup/restore, DR-drill
├── docs/                  # архитектура, интеграция ВетИС, отчёт аудита
├── Dockerfile
├── docker-compose.yml     # production-стек
├── docker-compose.dev.yml # PostgreSQL + Redis для локальной разработки
├── .env.example           # шаблон конфигурации
└── requirements.txt
```

---

## Решение проблем

| Симптом | Причина и решение |
|---|---|
| `Bind for 0.0.0.0:80 failed: port is already allocated` | Порт занят (IIS, Skype, другой веб-сервер). Укажите в `.env` `HTTP_PORT=8080` и `HTTPS_PORT=8443`, выполните `docker compose up -d` и откройте https://localhost:8443 |
| `env_file … required` или ошибка разбора `env_file` | Устаревший Docker Compose. Нужна версия 2.24+ (`docker compose version`); обновите Docker Desktop |
| Браузер: «Подключение не защищено» | Самоподписанный сертификат, это нормально для локальной установки. Для сервера используйте настоящий сертификат (см. выше) |
| `400 Bad Request` при открытии по IP или домену | Имени нет в `ALLOWED_HOSTS`. Добавьте его в `.env` и выполните `docker compose up -d` |
| `403 CSRF verification failed` за внешним прокси | Добавьте адрес сайта в `CSRF_TRUSTED_ORIGINS` (например, `https://farm.example.ru`) |
| `web` долго в статусе `starting` | При первом запуске применяются миграции и грузятся демо-данные, это занимает до 1–2 минут. Ход видно в `docker compose logs -f web` |
| `password authentication failed` после смены `DB_PASSWORD` | Пароль применяется только при создании тома. Верните прежний пароль или (⚠️ с потерей данных) выполните `docker compose down -v` |
| PDF-отчёт «висит» в ожидании | Не запущен фоновый воркер. Проверьте `docker compose ps celery-default` и `docker compose logs celery-default` |
| Health-check: `celery: error` | Воркер ещё стартует или упал. Смотрите `docker compose logs celery-default` |
| Windows: `exec /entrypoint.sh: no such file or directory` | Скрипты получили окончания строк CRLF. Репозиторий принудительно хранит их в LF (`.gitattributes`); переклонируйте репозиторий или выполните `git add --renormalize .` |
| Нужно начать с чистого листа | `docker compose down -v`, затем `docker compose up -d --build` (⚠️ удалит все данные) |

---

## Документация

- [docs/ARCHITECTURE_v4.5.md](docs/ARCHITECTURE_v4.5.md) — архитектура: модель данных, иммутабельность событий, RBAC, изоляция хозяйств
- [docs/INTEGRATION_VETIS.md](docs/INTEGRATION_VETIS.md) — интеграция с ВетИС (Хорриот): протокол, настройка, симулятор
- [docs/REVIEW_REPORT_2026-11.md](docs/REVIEW_REPORT_2026-11.md) — отчёт аудита: найденные и исправленные дефекты
