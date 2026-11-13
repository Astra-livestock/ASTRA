## Что и зачем

## Проверка

- [ ] `pytest --cov=apps --cov-fail-under=100`
- [ ] `ruff check .` и `mypy apps config`
- [ ] `python manage.py makemigrations --check --dry-run`
- [ ] Схема API обновлена (`python manage.py spectacular --file docs/openapi.yaml`), если менялся API
- [ ] Новый текст интерфейса переведён (`locale/en`), если он есть
- [ ] Запись в `CHANGELOG.md` → `[Unreleased]`
- [ ] Изоляция хозяйств и права ролей покрыты тестами (для новых эндпоинтов и страниц)
