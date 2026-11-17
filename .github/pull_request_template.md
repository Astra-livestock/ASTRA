## Что и зачем / What and why

## Проверка / Checks

- [ ] `pytest --cov=apps --cov-fail-under=100`
- [ ] `ruff check .` и / and `mypy apps config`
- [ ] `python manage.py makemigrations --check --dry-run`
- [ ] Схема API обновлена / API schema updated (`python manage.py spectacular --file docs/openapi.yaml`), если менялся API / if the API changed
- [ ] Новый текст интерфейса переведён / New interface text translated (`locale/en`)
- [ ] Документация обновлена на обоих языках / Docs updated in both languages (`docs/`, `docs/en/`)
- [ ] Запись в / Entry in `CHANGELOG.md` → `[Unreleased]`
- [ ] Изоляция хозяйств и права ролей покрыты тестами / Farm isolation and role permissions are covered by tests (для новых эндпоинтов и страниц / for new endpoints and pages)
