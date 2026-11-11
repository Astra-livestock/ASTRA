#!/usr/bin/env bash
# -----------------------------------------------------------------------------
# Intel RealSense SDK installer (Linux).
#
# Что делает:
#   1. Подключает официальный APT-репозиторий Intel.
#   2. Устанавливает librealsense2-utils, librealsense2-dev, librealsense2-dbg.
#   3. Устанавливает Python wrapper `pyrealsense2` в текущий venv/окружение.
#   4. Проверяет, что rs-enumerate-devices видит подключённую камеру.
#
# Поддерживает: Ubuntu 22.04 LTS, 24.04 LTS.
#
# ВАЖНО:
#   - librealsense — лицензия Apache 2.0 (https://github.com/IntelRealSense/librealsense/blob/master/LICENSE)
#   - pyrealsense2 — Apache 2.0 (часть librealsense)
#   - Установка требует sudo (apt-get).
#   - На WSL2 камеры по USB требуют usbipd-win (см. docs/CAMERA_SETUP_REALSENSE_D435.md).
#
# Если у вас другой дистрибутив — соберите librealsense из исходников:
# https://github.com/IntelRealSense/librealsense/blob/master/doc/installation.md
# -----------------------------------------------------------------------------
set -euo pipefail

PYREALSENSE_VERSION="${PYREALSENSE_VERSION:-2.58.1.10581}"
SKIP_SYSTEM_INSTALL="${SKIP_SYSTEM_INSTALL:-0}"

log() { printf '[install_realsense] %s\n' "$*" >&2; }
err() { printf '[install_realsense][ERROR] %s\n' "$*" >&2; }

# --- detect Ubuntu version ---
if ! command -v lsb_release >/dev/null 2>&1; then
    log "lsb-release не найден; ставим..."
    sudo apt-get update -qq
    sudo apt-get install -y --no-install-recommends lsb-release software-properties-common
fi

UBUNTU_CODENAME="$(lsb_release -cs)"
UBUNTU_VER="$(lsb_release -rs)"
log "Обнаружен Ubuntu ${UBUNTU_VER} (${UBUNTU_CODENAME})."

case "${UBUNTU_CODENAME}" in
    jammy|noble|focal)
        ;;
    *)
        log "Дистрибутив ${UBUNTU_CODENAME} не в списке официальных. Будем пробовать репозиторий jammy (22.04)."
        UBUNTU_CODENAME="jammy"
        ;;
esac

# --- step 1: APT repository (Intel) ---
if [ "${SKIP_SYSTEM_INSTALL}" != "1" ]; then
    log "Шаг 1: подключаем APT-репозиторий Intel RealSense."

    sudo mkdir -p /etc/apt/keyrings
    sudo apt-get install -y --no-install-recommends curl gnupg2 ca-certificates

    # Ключ Intel RealSense — официальный.
    curl -fsSL https://librealsense.intel.com/Debian/librealsense.pgp \
        | sudo tee /etc/apt/keyrings/librealsense.pgp >/dev/null

    echo "deb [signed-by=/etc/apt/keyrings/librealsense.pgp] https://librealsense.intel.com/Debian/apt-repo ${UBUNTU_CODENAME} main" \
        | sudo tee /etc/apt/sources.list.d/librealsense.list >/dev/null

    sudo apt-get update -qq

    log "Шаг 2: установка librealsense2 (apt)..."
    sudo apt-get install -y --no-install-recommends \
        librealsense2-utils \
        librealsense2-dkms \
        librealsense2-dev \
        librealsense2-dbg || {
            err "apt-install librealsense2 не удалось. Возможно, у вас не stock-ядро Ubuntu —"
            err "тогда нужна сборка из исходников: https://github.com/IntelRealSense/librealsense/blob/master/doc/installation.md"
            exit 1
        }
else
    log "SKIP_SYSTEM_INSTALL=1 → пропускаем установку apt-пакетов."
fi

# --- step 2: pyrealsense2 ---
PIP="${PIP:-pip}"
if ! command -v "${PIP}" >/dev/null 2>&1; then
    if command -v pip3 >/dev/null 2>&1; then
        PIP="pip3"
    else
        err "pip/pip3 не найден. Активируйте venv проекта и перезапустите скрипт."
        exit 1
    fi
fi

log "Шаг 3: установка pyrealsense2==${PYREALSENSE_VERSION} через ${PIP}..."
"${PIP}" install --upgrade "pyrealsense2==${PYREALSENSE_VERSION}"

# --- step 3: verify ---
log "Шаг 4: проверка через rs-enumerate-devices..."
if command -v rs-enumerate-devices >/dev/null 2>&1; then
    rs-enumerate-devices -s || log "rs-enumerate-devices завершился с ошибкой (камера не подключена?)"
else
    log "rs-enumerate-devices не найден — system installer не отработал."
fi

log "Шаг 5: проверка Python-импорта..."
python3 - <<'PY' || { err "import pyrealsense2 не сработал."; exit 1; }
import pyrealsense2 as rs
print(f"pyrealsense2 версия: {rs.__version__}")
ctx = rs.context()
devs = ctx.query_devices()
print(f"Подключено устройств: {len(devs)}")
for d in devs:
    print(f"  - {d.get_info(rs.camera_info.name)} (S/N {d.get_info(rs.camera_info.serial_number)})")
PY

log "Готово. Если камера подключена, она должна быть видна выше."
log "Дальше: docker compose --profile camera-agent up -d camera-agent"
