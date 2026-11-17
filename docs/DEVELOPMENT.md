**Русский** | [English](en/DEVELOPMENT.md)

# Разработка

Локальное окружение, тесты, проверки качества, CI и структура репозитория. Правила для изменений — [CONTRIBUTING.md](../CONTRIBUTING.md).

## Локальная разработка

Приложение запускается из виртуального окружения Python, а PostgreSQL и Redis — в Docker (`docker-compose.dev.yml`, проект `astra-dev`, порты только на 127.0.0.1). **Требования:** Python 3.12+, Docker.

```bash
cp .env.example .env
```

```bash
docker compose -f docker-compose.dev.yml up -d
```

```bash
python -m venv venv
```

Активация окружения: Windows — `venv\Scripts\activate`, Linux и macOS — `source venv/bin/activate`. Зависимости приложения и инструменты (pytest, ruff, mypy):

```bash
pip install -r requirements-dev.txt
```

```bash
python manage.py migrate
```

```bash
python manage.py seed_test_data
```

Демо-данные на английском (клички, группы, корма, уведомления) — `python manage.py seed_test_data --language en`.

Сервер разработки (http://127.0.0.1:8000):

```bash
python manage.py runserver
```

Фоновые задачи — в отдельном терминале (на Windows нужен `--pool=solo`):

```bash
celery -A config worker -l info -Q default,cv,cv_lab --pool=solo
```

Планировщик (по желанию):

```bash
celery -A config beat -l info --scheduler django_celery_beat.schedulers:DatabaseScheduler
```

- Локально используются настройки `config.settings.dev`: DEBUG, HTTP, упрощённые пароли, письма в консоль, читаемые логи.
- **PDF на Windows без Docker не генерируется:** WeasyPrint требует библиотеки GTK. Установите [GTK runtime](https://github.com/tschoonj/GTK-for-Windows-Runtime-Environment-Installer) или проверяйте PDF в Docker-стеке.
- **Обучение моделей локально** — через образ `trainer` (`docker compose --profile training …`); в `requirements.txt` PyTorch и Ultralytics не входят намеренно.

**Переводы.** Новый русский текст в шаблонах оборачивается в `{% translate %}` / `{% blocktranslate %}`, в Python — в `gettext` / `gettext_lazy`, в статическом JS — в `gettext()`. Тексты, которые создаются в базе (уведомления, справочники видов и пород), хранят оба языка: поля `*_en` и `apps.core.i18n.bilingual`. Затем каталог обновляется и компилируется (в Linux-контейнере с gettext): `bash scripts/update-translations.sh`, после чего переводы дописываются в `locale/en/LC_MESSAGES/*.po` и скрипт запускается ещё раз. Тест `apps/core/tests/test_i18n.py` не пропустит русский текст вне тегов перевода и строки без перевода.

**Зависимости.** Прямые — `requirements.txt` (и `requirements-training.txt` для образа обучения), точные версии с хэшами — `requirements.lock` и `requirements-training.lock`. После изменения пересоздайте lock-файлы (выполняется в Linux-контейнере): `bash scripts/lock-requirements.sh`. Образы Docker закреплены по digest; обновление — `bash scripts/update-image-pins.sh`.

## Тесты и качество

Около 2400 тестов на pytest (PostgreSQL и Redis, как в production; SQLite не используется). Покрытие кода приложений — 100 % строк; CI не пропускает изменения, которые его снижают.

| Вид | Где | Что проверяет |
|---|---|---|
| Модели и правила учёта | `test_models*.py`, `test_services*.py`, `test_immutability.py`, `test_concurrency.py` | Цепочки коррекций и отмен, пересчёт состояния, неизменяемость событий и телеметрии, конкурентные коррекции |
| API и права | `test_api*.py`, `test_rbac*.py`, `test_closed_by_default.py`, `test_*security*.py` | Матрица ролей для каждого эндпоинта и страницы, 401/403/404, изоляция хозяйств, отзыв токенов, служебные токены |
| Веб и шаблоны | `test_web*.py`, `test_*html_smoke.py`, `apps/core/tests/test_templates_exist.py` | Страницы и формы под ролями; все шаблоны, на которые ссылается код, существуют |
| ВетИС | `apps/integration/tests/` | Outbox, AMS, повторы, ошибки транспорта, сверка, безопасный разбор XML, «тихие» ошибки с трассировкой |
| Камеры и CV | `apps/cameras/tests/`, `apps/cv/tests/` | Адаптеры, трекер и пересечения (property-based), инференс ONNX: оба формата выхода, обратное преобразование letterbox |
| Лаборатория и обучение | `apps/cv_lab/tests/` | Импорт форматов, mAP против COCOeval, выборки train/val, конвейер дообучения (экспорт ONNX, регистрация версии, дообучение от `.pt`), JSON без NaN |
| IoT | `apps/iot/tests/` | Разбор топиков и payload, идемпотентность, триггер БД, учётные записи брокера (хеш сверен с `mosquitto_passwd`), безопасность API |
| Эксплуатация | `apps/monitoring/tests/` | Health (в том числе брокер MQTT), бэкапы, проверки конфигурации |
| Интернационализация | `apps/core/tests/test_i18n.py`, `apps/accounts/tests/test_cov_demo_english.py` | Каждая строка интерфейса переведена; в английских демо-данных нет кириллицы |
| Контракт API | `test_openapi*` | Схема генерируется без предупреждений и совпадает с `docs/openapi.yaml` |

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

После изменения API обновите схему: `python manage.py spectacular --file docs/openapi.yaml`. Тесты подключаются к базе с учётными данными из `.env`; переопределение — `TEST_DB_HOST`, `TEST_DB_USER`, `TEST_DB_PASSWORD`, `TEST_REDIS_URL`, `TEST_BROKER_URL`.

**Нагрузочный сценарий** (против поднятого стека; бюджет p95 < 500 мс и 0 ошибок 5xx): `pip install locust==2.32.4`, затем `locust -f loadtests/locustfile.py --host https://localhost --headless -u 20 -r 5 -t 2m`.

**Браузерная проверка** (против поднятого стека или `runserver` с данными `seed_test_data`): `pip install -r requirements-e2e.txt`, `python -m playwright install chromium`, затем `SMOKE_PASSWORD=… python scripts/browser_smoke.py --base-url http://127.0.0.1:8000 [--lang en]`. Скрипт входит под администратором демо-хозяйства, обходит все страницы в Chromium и завершается с ошибкой, если есть ошибки JavaScript или нарушения WCAG 2.1 A/AA уровня critical/serious (axe-core); отчёт — `browser-smoke-report.json`.

**CI** ([`.github/workflows/ci.yml`](../.github/workflows/ci.yml)) на каждый push:

- **test:** ruff, mypy, миграции, `check --deploy`, pytest с покрытием на PostgreSQL 17 и Redis 7;
- **infra:** `docker compose config`, закрепление образов по digest (все профили), актуальность lock-файлов, ShellCheck, Hadolint;
- **stack-smoke:** стек поднимается «как у пользователя», health, закрытые файлы, бэкап, DR-drill, заголовки безопасности, страница обслуживания, PITR `--verify`, браузерная проверка всех страниц на русском и английском (`scripts/browser_smoke.py`);
- **security-scan:** pip-audit (оба lock-файла, `requirements-dev.txt` и `requirements-e2e.txt`), Trivy (зависимости, образ приложения, сторонние образы; CRITICAL/HIGH). Принятые находки со сроком пересмотра — `.trivyignore`.

## Структура репозитория

```
├── apps/
│   ├── accounts/          # хозяйства, пользователи, роли (RBAC), регистрация, аудит, защита входа
│   ├── core/              # животные, группы, породы, идентификаторы, вложения, импорт/экспорт, PWA
│   ├── events/            # неизменяемые события: взвешивания, перемещения, выбраковка
│   ├── veterinary/        # ветеринарные действия, препараты, планы
│   ├── species_*/         # видовые модули: МРС, КРС молочный/мясной, лошади
│   ├── analytics/         # дашборды, графики, PDF-отчёты (WeasyPrint)
│   ├── notifications/     # уведомления и email
│   ├── integration/       # ВетИС: outbox, транспорт (SOAP/симулятор), операции, справочники, сверка
│   ├── cis/               # выгрузки в гос-системы стран СНГ, страновые профили
│   ├── cameras/           # камеры: адаптеры (USB, RTSP, RealSense, ZED 2i), запись, агент камер
│   ├── cv/                # подсчёт поголовья, обработка видео, оценка состояния, реестр моделей (ONNX)
│   ├── cv_lab/            # лаборатория CV: датасеты, разметка, метрики, обучение и дообучение YOLO
│   ├── iot/               # устройства IoT, телеметрия, MQTT-консьюмер, учётные записи брокера
│   ├── feed/              # склад кормов
│   ├── rations/           # рационы и назначения
│   ├── finance/           # затраты, доходы, себестоимость
│   ├── licensing/         # лицензии, функции тарифа, support-токены
│   └── monitoring/        # health-check, бэкапы, базовые копии, проверки сервера
├── config/                # settings (base / dev / prod / test), celery, gunicorn, urls, форматы дат
├── locale/                # английский перевод интерфейса (gettext)
├── templates/             # HTML-шаблоны (Bootstrap 5)
├── static/                # PWA, разметчик CV, вендорные JS/CSS (без CDN)
├── models/                # манифест предобученных моделей (веса скачиваются отдельно, scripts/download_models.py)
├── mosquitto/             # брокер MQTT (профиль iot): конфигурация, запуск, инструкция
├── nginx/                 # reverse proxy + TLS, страница обслуживания
├── postgres/              # postgresql.conf, pg_hba.conf, архивация WAL
├── seaweedfs/             # S3-хранилище (профиль storage)
├── scripts/               # entrypoint, бэкапы, PITR, DR-drill, deploy, lock-файлы, SDK камер, проверка камер
├── loadtests/             # нагрузочный сценарий Locust
├── docs/                  # руководство, развёртывание, API, модель данных, CV, ВетИС, безопасность; en/ — на английском
├── .github/workflows/     # CI
├── Dockerfile             # образы app и trainer
├── docker-compose.yml     # production-стек с профилями training, iot, storage
├── docker-compose.dev.yml # PostgreSQL + Redis для локальной разработки
├── .env.example           # шаблон конфигурации
├── requirements*.txt / requirements*.lock
└── CHANGELOG.md
```
