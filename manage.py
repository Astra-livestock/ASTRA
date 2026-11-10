#!/usr/bin/env python
"""Django's command-line utility for administrative tasks."""
import os
import sys


def main():
    # По умолчанию — разработка (локальный запуск, README «Разработка»). В Docker
    # значение задаётся явно (docker-compose.yml, x-app: config.settings.prod), а
    # wsgi/asgi по умолчанию берут prod: они используются только сервером (OPS-L6).
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.dev")
    try:
        from django.core.management import execute_from_command_line
    except ImportError as exc:
        raise ImportError(
            "Couldn't import Django. Are you sure it's installed and "
            "available on your PYTHONPATH environment variable? Did you "
            "forget to activate a virtual environment?"
        ) from exc
    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()
