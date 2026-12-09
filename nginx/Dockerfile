# nginx — внешний TLS-прокси АСТРА (сервис nginx в docker-compose.yml).
#
# Основа — официальный образ актуальной stable-ветки nginx, закреплённый по
# digest (обновление — scripts/update-image-pins.sh). При сборке обновляются
# пакеты Alpine: исправления безопасности OpenSSL, busybox и libxml2 выходят
# раньше, чем пересобирается официальный образ. Поэтому образ пересобирается
# при каждом развёртывании (scripts/deploy.sh) и в CI проверяется Trivy.
FROM nginx:1.30-alpine@sha256:8eb04fe3b385090e9aa02961f77398ad09b6bf33ab07f6669a5bb7acce22c0d3

# hadolint ignore=DL3017
RUN apk upgrade --no-cache
