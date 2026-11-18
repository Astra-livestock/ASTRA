"""
Конфигурация gunicorn (CMD в Dockerfile). Параметры переопределяются
переменными окружения GUNICORN_* без пересборки образа.
"""
import multiprocessing
import os

bind = "0.0.0.0:8000"
# Воркеры: по умолчанию 2×CPU+1, но не больше 4. Воркер занимает 120-135 МиБ,
# 4 воркера — около половины лимита памяти web (WEB_MEMORY_LIMIT, 1 ГиБ).
# Больше воркеров — только вместе с увеличением лимита (docs/DEPLOYMENT.md).
workers = int(os.environ.get("GUNICORN_WORKERS", min(multiprocessing.cpu_count() * 2 + 1, 4)))
threads = int(os.environ.get("GUNICORN_THREADS", 2))
timeout = int(os.environ.get("GUNICORN_TIMEOUT", 120))
graceful_timeout = 30
keepalive = 5
# Heartbeat-файлы воркеров в памяти, а не на overlayfs: иначе под нагрузкой
# на диск (бэкап, импорт) возможны ложные таймауты воркеров
worker_tmp_dir = "/dev/shm"
# Периодический перезапуск воркеров — страховка от утечек памяти
max_requests = 1000
max_requests_jitter = 100
# Логи в stdout/stderr — их собирает Docker (ротация в docker-compose.yml)
accesslog = "-"
errorlog = "-"
loglevel = os.environ.get("GUNICORN_LOGLEVEL", "info")
forwarded_allow_ips = "*"  # за nginx в изолированной сети Docker
