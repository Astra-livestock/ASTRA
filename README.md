# АСТРА — учёт сельскохозяйственных животных

Дипломный проект: веб-платформа учёта поголовья (МРС, КРС молочный/мясной, лошади) с ветеринарным модулем, аналитикой, PWA-сканером идентификаторов и интеграцией с ФГИС ВетИС (Хорриот).

**Стек:** Django 5.2 · Django REST Framework · PostgreSQL 17 · Redis 7 · Celery 5 (worker + beat) · nginx (TLS) · WeasyPrint · Bootstrap.

## Возможности

- Карточки животных, группы содержания, породы, идентификаторы (бирка, RFID, УИН и др.), вложения.
- События — неизменяемые (immutable) с политикой коррекции/отмены: взвешивания, перемещения, выбраковка, ветеринарные действия; актуальное состояние животного пересчитывается из цепочки событий.
- Ролевая модель (admin / vet / zootech / viewer / support / temp_admin), изоляция данных хозяйств (tenant), аудит-лог, отзыв JWT.
- Ветеринария: препараты со сроками ожидания, планы процедур, напоминания о просрочках.
- Аналитика (Chart.js), дашборд здоровья стада, PDF-карточки и отчёты (асинхронно через Celery).
- Импорт/экспорт Excel, обмен с СЕЛЭКС (CSV, Windows-1251).
- Интеграция ВетИС.API: outbox-паттерн, двухфазный AMS-протокол, WS-Security, справочники Цербера, reconciliation; mock-контур для разработки.
- Эксплуатация: health-check, ежедневный `pg_dump`, WAL-архив, DR-drill.

## Быстрый старт (Docker)

```bash
cp .env.example .env            # задать SECRET_KEY и DB_PASSWORD
bash scripts/generate_certs.sh  # самоподписанный сертификат для nginx
docker compose up -d --build
docker compose exec web python manage.py seed_test_data
```

Откройте https://localhost — тестовые пользователи `admin@astra.local`, `vet@astra.local`, `zootech@astra.local`, `viewer@astra.local` (пароль `testpass123`, только для демо-данных).

Проверка: `curl -k https://localhost/api/health/` → `"status": "healthy"`.

## Локальная разработка

```bash
docker compose -f docker-compose.dev.yml up -d   # Postgres + Redis
python -m venv venv
venv/Scripts/python -m pip install -r requirements.txt   # Linux/macOS: venv/bin/python
venv/Scripts/python manage.py migrate
venv/Scripts/python manage.py seed_test_data
venv/Scripts/python manage.py runserver
venv/Scripts/python -m celery -A config worker -l info -Q default --pool=solo
```

Тесты: `pytest` (нужны Postgres и Redis, параметры — переменные `TEST_DB_*`, см. `config/settings/test.py`). Линтер: `ruff check .`.

## Документация

- [docs/ARCHITECTURE_v4.5.md](docs/ARCHITECTURE_v4.5.md) — архитектура
- [docs/INTEGRATION_VETIS.md](docs/INTEGRATION_VETIS.md) — интеграция с ВетИС
- [docs/REVIEW_REPORT_2026-11.md](docs/REVIEW_REPORT_2026-11.md) — отчёт аудита и запуска (11.2026)
