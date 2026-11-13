# =============================================================================
# Образы АСТРА
#   target app     — приложение (web, celery-default, celery-beat, certs):
#                    CV-инференс через ONNX Runtime, без PyTorch и Ultralytics;
#   target trainer — app + PyTorch (CPU) и Ultralytics для обучения и
#                    дообучения моделей (сервис celery-trainer, профиль training).
#                    Ultralytics — AGPL-3.0, см. requirements-training.txt.
# Зависимости ставятся в venv строго по хэшам из lock-файлов (воспроизводимо),
# в финальные образы попадает только venv.
# =============================================================================

# --- Этап 1: зависимости ------------------------------------------------------
FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b AS deps

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

WORKDIR /build
COPY requirements.lock .
# --require-hashes: пакеты ставятся ровно тех версий и с теми хэшами, что в
# lock-файле — сборка воспроизводима и защищена от подмены пакетов в PyPI
RUN pip install --require-hashes --no-deps -r requirements.lock && pip check


# --- Этап 1b: зависимости обучения (поверх основных) -----------------------------
FROM deps AS trainer-deps
COPY requirements-training.lock .
# PyTorch CPU — с индекса pytorch.org; целостность гарантируют хэши lock-файла.
# --no-deps: opencv-python из зависимостей ultralytics не ставится — используется
# opencv-python-headless основного образа (тот же модуль cv2).
RUN pip install --require-hashes --no-deps \
        --extra-index-url https://download.pytorch.org/whl/cpu \
        -r requirements-training.lock


# --- Этап 2: образ приложения ----------------------------------------------------
FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b AS app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"

# Non-root user (§12.3)
RUN groupadd -r django && useradd -r -g django -d /app -s /sbin/nologin django && \
    groupadd -g 1883 mqtt && usermod -aG mqtt django
# gid 1883 — группа брокера Mosquitto: общий том mqtt_auth (профиль iot)

# Системные пакеты: PostgreSQL client (pg_dump/pg_restore), curl (healthcheck),
# openssl (TLS-сертификат для nginx, сервис certs), библиотеки WeasyPrint,
# libmagic (проверка типа загружаемых видео по содержимому), libglib (OpenCV).
# upgrade: security-обновления пакетов базового образа (Trivy, §12.1) — осознанно
# в ущерб побитовой воспроизводимости слоя ОС (Python-зависимости закреплены).
RUN apt-get update && \
    apt-get upgrade -y --no-install-recommends && \
    apt-get install -y --no-install-recommends \
        postgresql-client curl openssl \
        libpango-1.0-0 libpangocairo-1.0-0 libgdk-pixbuf-2.0-0 \
        libcairo2 shared-mime-info libmagic1 libglib2.0-0 && \
    rm -rf /var/lib/apt/lists/*

COPY --from=deps /opt/venv /opt/venv

WORKDIR /app

# App code
COPY manage.py .
COPY config ./config
COPY apps ./apps
COPY templates ./templates
COPY locale ./locale
COPY static ./static
COPY scripts ./scripts
COPY models ./models

# Каталоги: static, media, backups, /var/lib/astra (том app_secrets — SECRET_KEY)
RUN mkdir -p /app/staticfiles /app/media /app/mqtt_auth /backups /var/lib/astra && \
    chown -R django:django /app /backups /var/lib/astra && \
    chown django:mqtt /app/mqtt_auth && chmod 2770 /app/mqtt_auth

COPY scripts/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

USER django

EXPOSE 8000

ENTRYPOINT ["/entrypoint.sh"]
# Параметры gunicorn — в config/gunicorn_conf.py (воркеры, таймауты, логи)
CMD ["gunicorn", "config.wsgi:application", "-c", "config/gunicorn_conf.py"]


# --- Этап 3: образ обучения ----------------------------------------------------
FROM app AS trainer
COPY --from=trainer-deps /opt/venv /opt/venv
# Настройки и загруженные веса Ultralytics — в томе media (переживают пересоздание).
# YOLO_AUTOINSTALL=false: Ultralytics не доустанавливает пакеты из сети во время
# работы — состав образа задаёт только requirements-training.lock.
ENV YOLO_CONFIG_DIR=/app/media/cv_lab/ultralytics \
    YOLO_AUTOINSTALL=false
# Слушает только очередь обучения; одна задача за раз (обучение занимает все ядра)
CMD ["celery", "-A", "config", "worker", "-l", "info", "-Q", "cv_lab_training", "-c", "1", "-n", "trainer@%h"]
