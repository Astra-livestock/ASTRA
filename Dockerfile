FROM python:3.12-slim

# Non-root user (§12.3)
RUN groupadd -r django && useradd -r -g django -d /app -s /sbin/nologin django

# System deps: PostgreSQL client (pg_dump), curl (healthcheck), openssl (TLS-сертификат
# для nginx, сервис certs), WeasyPrint (FIX P1-3)
# upgrade: security-обновления пакетов базового образа (Trivy, §12.1)
RUN apt-get update && \
    apt-get upgrade -y --no-install-recommends && \
    apt-get install -y --no-install-recommends \
        postgresql-client curl openssl \
        libpango-1.0-0 libpangocairo-1.0-0 libgdk-pixbuf-2.0-0 \
        libcairo2 libffi-dev shared-mime-info && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Python deps — cached layer
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# App code
COPY manage.py .
COPY config ./config
COPY apps ./apps
COPY templates ./templates
COPY static ./static
COPY scripts ./scripts

# Dirs for static, media, backups
# /var/lib/astra — том app_secrets (автогенерируемый SECRET_KEY)
RUN mkdir -p /app/staticfiles /app/media /backups /var/lib/astra && \
    chown -R django:django /app /backups /var/lib/astra

# Entrypoint
COPY scripts/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

USER django

EXPOSE 8000

ENTRYPOINT ["/entrypoint.sh"]
CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "3", "--timeout", "120"]
