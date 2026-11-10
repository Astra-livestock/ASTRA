"""
Конфигурация gunicorn (CMD в Dockerfile). Параметры переопределяются
переменными окружения GUNICORN_* без пересборки образа.
"""
import multiprocessing
import os

bind = "0.0.0.0:8000"
# Синхронные воркеры: по умолчанию 2×CPU+1, но не больше 8 (сервер фермы)
workers = int(os.environ.get("GUNICORN_WORKERS", min(multiprocessing.cpu_count() * 2 + 1, 8)))
threads = int(os.environ.get("GUNICORN_THREADS", 2))
timeout = int(os.environ.get("GUNICORN_TIMEOUT", 120))
graceful_timeout = 30
keepalive = 5
# Heartbeat-файлы воркеров в памяти, а не на overlayfs: иначе под нагрузкой
# на диск (бэкап, импорт) возможны ложные таймауты воркеров (F-L5)
worker_tmp_dir = "/dev/shm"
# Периодический перезапуск воркеров — страховка от утечек памяти
max_requests = 1000
max_requests_jitter = 100
# Логи в stdout/stderr — их собирает Docker (ротация в docker-compose.yml)
accesslog = "-"
errorlog = "-"
loglevel = os.environ.get("GUNICORN_LOGLEVEL", "info")
forwarded_allow_ips = "*"  # за nginx в изолированной сети Docker
