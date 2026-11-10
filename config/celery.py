import os

from celery import Celery

# Как manage.py: dev для локального запуска, в Docker задаётся явно (OPS-L6)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.dev")

app = Celery("farmiq")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()
