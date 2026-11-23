**Русский** | [English](CONTRIBUTING.en.md)

# Участие в разработке АСТРА

## Окружение

Как поднять PostgreSQL и Redis, виртуальное окружение и сервер разработки —
[docs/DEVELOPMENT.md](docs/DEVELOPMENT.md#локальная-разработка). Кратко:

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

С ключом `--language en` демо-данные создаются на английском.

## Порядок работы

1. Ветка от `main`: `feature/<кратко>`, `fix/<кратко>`.
2. Небольшие коммиты; сообщение — по-русски, в повелительном или
   описательном виде: что изменилось и зачем («Импорт COCO: пропуск кадров
   без изображения»).
3. Pull request в `main`; CI должен быть зелёным, ревью — хотя бы один
   участник.

## Что должно быть в каждом изменении

| Что | Как проверить |
|---|---|
| Тесты на новое поведение и на исправленную ошибку | `pytest` |
| Покрытие `apps/` — 100 % строк | `pytest --cov=apps --cov-fail-under=100` |
| Стиль и типовые ошибки | `ruff check .` |
| Типы | `mypy apps config` |
| Миграции синхронны с моделями | `python manage.py makemigrations --check --dry-run` |
| Схема API актуальна (если менялся API) | `python manage.py spectacular --file docs/openapi.yaml` |
| Переводы (если менялся текст интерфейса) | `bash scripts/update-translations.sh`, затем перевод в `locale/en/LC_MESSAGES/*.po` |
| Документация на обоих языках (если менялась) | правка `docs/*.md` и `docs/en/*.md` вместе |
| Запись в `CHANGELOG.md`, раздел `[Unreleased]` | вручную |

Строки, которые нельзя выполнить в тестовом окружении, исключаются из
покрытия только с пояснением рядом (`# pragma: no cover — причина`). Для
аппаратных SDK (RealSense, ZED, pynvml) и внешних сервисов используйте
подменные модули через `sys.modules` — примеры в
`apps/cameras/tests/test_cov_realsense.py` и
`apps/cv_lab/tests/test_cov_runner_branches.py`.

## Где что находится

| Задача | Файлы |
|---|---|
| Модель или поле | `apps/<приложение>/models.py`, миграция, сериализатор и форма; тесты изоляции хозяйств и прав |
| Эндпоинт API | `apps/<приложение>/views.py`, `urls.py`; право в `RBAC_MATRIX` (`apps/accounts/permissions.py`); `docs/openapi.yaml` |
| Страница интерфейса | `apps/<приложение>/web_views.py`, `web_urls.py`, `templates/<приложение>/`; пункт бокового меню — `templates/base.html` |
| Подсчёт камерой | детекция, трекер и зоны — `apps/cv/pipelines/counting.py`; обработка видео — `apps/cv/video_processing.py`; проверка и сверка — `apps/cv/services.py` |
| Лаборатория CV и оценка моделей | `apps/cv_lab/` (метрики — `metrics/`, прогоны — `services/runner.py`, команда `cv_evaluate`) |
| Обмен с ВетИС | `apps/integration/`: outbox и обработка — `services.py`, операции — `operations/`, транспорт SOAP и симулятор — `transport/` |
| Фоновые задачи и расписание | `apps/<приложение>/tasks.py`; расписание — `CELERY_BEAT_SCHEDULE` в `config/settings/base.py` |
| Параметр конфигурации | `config/settings/base.py`, `.env.example`, `docs/DEPLOYMENT.md` (RU и EN) |
| Демо-хозяйство | `apps/accounts/management/commands/seed_test_data.py` и `_demo_*.py` |
| CI и выпуск | `.github/workflows/` (`ci.yml`, `tests.yml`, `release.yml`, `security-weekly.yml`) |

Инварианты, которые нельзя нарушать, и тесты к ним перечислены в
[README](README.md#инварианты-данных).

## Правила кода

- **Изоляция хозяйств.** Любой запрос к данным ограничивается хозяйством
  пользователя; чужой UUID — 404. Проверка — в queryset и в `save()` модели.
- **Права.** Новые эндпоинты и страницы подключаются к матрице RBAC
  (`apps/accounts/permissions.py`); тесты матрицы ролей обязательны.
- **События учёта неизменяемы.** Исправление — коррекцией или отменой с
  указанием причины, без UPDATE/DELETE.
- **Время — с часовым поясом** (`django.utils.timezone`, правило ruff DTZ).
- **Данные для JavaScript** — только фильтром `json_script` (или `json.dumps`
  во view), никогда `{{ data|safe }}`: иначе в странице окажется repr Python и
  возможен XSS. Все страницы проверяет `apps/core/tests/test_cov_page_data.py`.
- **Доступность.** У поля формы — `<label for="…">` с `id` поля; у ссылки или
  кнопки из одной иконки — `aria-label` (и `title` для подсказки); цвет текста
  — с контрастом не меньше 4,5:1. Шаблоны проверяет
  `apps/core/tests/test_cov_a11y_templates.py`, страницы в браузере —
  `scripts/browser_smoke.py` (axe-core) в CI.
- **Скрипты и CSP.** Встроенный скрипт — только `<script nonce="{{ csp_nonce }}">`;
  обработчики `onclick="…"` и ссылки `javascript:` браузер не выполнит. События —
  атрибутами `data-action="fn"` (+ `data-args='[…]'`), `data-change-action`,
  `data-autosubmit`, `data-confirm` (`static/js/actions.js`). Функция для
  `data-action` должна быть в реестре `ACTIONS` в `actions.js`. Проверяет
  `apps/core/tests/test_cov_csp.py`.
- **Тексты интерфейса** — через `gettext` / `{% translate %}`; русский текст
  вне тегов перевода не пройдёт `apps/core/tests/test_i18n.py`. Исходный язык
  интерфейса — русский; у каждой строки должен быть английский перевод в
  `locale/en`.
- **Секреты** — только из переменных окружения или файлов `*_FILE`, не в коде
  и не в репозитории. Абсолютные пути машины разработчика в репозиторий не
  попадают.
- **Зависимости** — точные версии в `requirements*.txt`, затем
  `bash scripts/lock-requirements.sh`; образы Docker закрепляются по digest
  (`bash scripts/update-image-pins.sh`).

## Выпуск версии

1. Перенести записи из `[Unreleased]` в новый раздел `## [X.Y.Z] — дата`
   в `CHANGELOG.md` и `CHANGELOG.en.md`, дописать «Действия при обновлении».
2. Обновить версию в `config/settings/base.py` (`SPECTACULAR_SETTINGS["VERSION"]`)
   и схему `docs/openapi.yaml`.
3. Тег `vX.Y.Z` на коммите в `main`. Workflow
   [`release.yml`](.github/workflows/release.yml) соберёт архив исходников,
   SBOM (CycloneDX), контрольные суммы и опубликует GitHub Release с
   описанием из `CHANGELOG.md`.

## Уязвимости

Не публикуйте их в issues — порядок в [SECURITY.md](SECURITY.md).
