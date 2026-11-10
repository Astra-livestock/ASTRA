# =============================================================================
# Образ приложения АСТРА (web, celery-default, celery-beat, certs)
# Двухэтапная сборка: зависимости ставятся в venv строго по хэшам из
# requirements.lock (воспроизводимо), в финальный образ попадает только venv.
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


# --- Этап 2: финальный образ ----------------------------------------------------
FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"

# Non-root user (§12.3)
RUN groupadd -r django && useradd -r -g django -d /app -s /sbin/nologin django

# Системные пакеты: PostgreSQL client (pg_dump/pg_restore), curl (healthcheck),
# openssl (TLS-сертификат для nginx, сервис certs), библиотеки WeasyPrint.
# upgrade: security-обновления пакетов базового образа (Trivy, §12.1) — осознанно
# в ущерб побитовой воспроизводимости слоя ОС (Python-зависимости закреплены).
RUN apt-get update && \
    apt-get upgrade -y --no-install-recommends && \
    apt-get install -y --no-install-recommends \
        postgresql-client curl openssl \
        libpango-1.0-0 libpangocairo-1.0-0 libgdk-pixbuf-2.0-0 \
        libcairo2 shared-mime-info && \
    rm -rf /var/lib/apt/lists/*

COPY --from=deps /opt/venv /opt/venv

WORKDIR /app

# App code
COPY manage.py .
COPY config ./config
COPY apps ./apps
COPY templates ./templates
COPY static ./static
COPY scripts ./scripts

# Каталоги: static, media, backups, /var/lib/astra (том app_secrets — SECRET_KEY)
RUN mkdir -p /app/staticfiles /app/media /backups /var/lib/astra && \
    chown -R django:django /app /backups /var/lib/astra

COPY scripts/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

USER django

EXPOSE 8000

ENTRYPOINT ["/entrypoint.sh"]
# Параметры gunicorn — в config/gunicorn_conf.py (воркеры, таймауты, логи)
CMD ["gunicorn", "config.wsgi:application", "-c", "config/gunicorn_conf.py"]
