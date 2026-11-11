#!/usr/bin/env bash
# -----------------------------------------------------------------------------
# Stereolabs ZED SDK installer (Linux).
#
# ВАЖНО:
#   - ZED SDK — проприетарное ПО Stereolabs. Включать в репозиторий нельзя.
#     Установщик распространяется только с https://www.stereolabs.com/developers/release/
#     ToS: https://www.stereolabs.com/developers/license
#   - Требуется NVIDIA GPU и CUDA Toolkit (12 или 13).
#     ZED 2i без GPU умеет только базовый RGB/SVO; depth — на CPU очень медленно.
#   - Python wrapper `pyzed.sl` ставится скриптом get_python_api.py из SDK
#     (не из PyPI — он там не публикуется).
#
# Что делает скрипт:
#   1. Проверяет наличие nvidia-smi и cuda.
#   2. Скачивает .run installer ZED SDK (требует подтверждения пользователя).
#   3. Запускает .run installer.
#   4. Запускает get_python_api.py — ставит pyzed.sl в текущий venv.
#   5. Проверяет видимость ZED-устройств.
#
# Поддерживается: Ubuntu 22.04, 24.04, 26.x.
# Использование:
#   bash scripts/install_zed_sdk.sh
#   ZED_SDK_VERSION=5.3.0 CUDA_VERSION=12 bash scripts/install_zed_sdk.sh
# -----------------------------------------------------------------------------
set -euo pipefail

ZED_SDK_VERSION="${ZED_SDK_VERSION:-5.3.0}"
CUDA_VERSION="${CUDA_VERSION:-12}"   # 12 или 13
DOWNLOAD_DIR="${DOWNLOAD_DIR:-/tmp/farmiq-zed}"
PIP="${PIP:-pip}"

log() { printf '[install_zed] %s\n' "$*" >&2; }
err() { printf '[install_zed][ERROR] %s\n' "$*" >&2; }

# --- detect Ubuntu version ---
if ! command -v lsb_release >/dev/null 2>&1; then
    sudo apt-get update -qq
    sudo apt-get install -y --no-install-recommends lsb-release
fi
UBUNTU_VER="$(lsb_release -rs)"
UBUNTU_MAJOR="${UBUNTU_VER%%.*}"
log "Обнаружен Ubuntu ${UBUNTU_VER}."

case "${UBUNTU_MAJOR}" in
    22|24|26) ;;
    *)
        err "Ubuntu ${UBUNTU_VER} не в списке официально поддерживаемых ZED SDK 5.3."
        err "Возможные варианты: продолжить (UBUNTU_OVERRIDE=1) или установить SDK вручную."
        if [ "${UBUNTU_OVERRIDE:-0}" != "1" ]; then exit 1; fi
        ;;
esac

# --- check NVIDIA & CUDA ---
if ! command -v nvidia-smi >/dev/null 2>&1; then
    err "nvidia-smi не найден. ZED SDK требует NVIDIA GPU + драйвер."
    err "Установите драйвер: https://www.nvidia.com/Download/index.aspx"
    err "Без GPU можно работать только в режиме «RGB only» — но это вырожденный случай."
    if [ "${NO_GPU_OK:-0}" != "1" ]; then exit 1; fi
fi
log "GPU OK."

if ! command -v nvcc >/dev/null 2>&1; then
    log "CUDA Toolkit (nvcc) не найден. ZED SDK ставит свой runtime, но для разработки лучше иметь nvcc."
fi

# --- download SDK ---
mkdir -p "${DOWNLOAD_DIR}"
INSTALLER_NAME="ZED_SDK_Ubuntu${UBUNTU_MAJOR}_cuda${CUDA_VERSION}_v${ZED_SDK_VERSION}.run"
INSTALLER_URL="https://download.stereolabs.com/zedsdk/${ZED_SDK_VERSION%.*}/cu${CUDA_VERSION}/ubuntu${UBUNTU_MAJOR}"
INSTALLER_PATH="${DOWNLOAD_DIR}/${INSTALLER_NAME}"

if [ -f "${INSTALLER_PATH}" ] && [ "${FORCE_DOWNLOAD:-0}" != "1" ]; then
    log "Установщик уже скачан: ${INSTALLER_PATH}"
else
    log "Качаем ZED SDK ${ZED_SDK_VERSION} для Ubuntu ${UBUNTU_MAJOR}, CUDA ${CUDA_VERSION}..."
    log "URL: ${INSTALLER_URL}"
    # Stereolabs использует серверный redirect; добавляем -L и не упираемся в код.
    curl -fsSL "${INSTALLER_URL}" -o "${INSTALLER_PATH}" || {
        err "Скачивание не удалось. Возможно, версия/CUDA-комбинация недоступна."
        err "Откройте https://www.stereolabs.com/developers/release/ и подберите подходящую сборку."
        err "Затем сохраните файл в ${INSTALLER_PATH} и перезапустите скрипт с SKIP_DOWNLOAD=1."
        exit 1
    }
fi

chmod +x "${INSTALLER_PATH}"

# --- run installer ---
log "Запускаем installer (потребуется sudo и интерактивное подтверждение лицензии Stereolabs)."
sudo "${INSTALLER_PATH}" -- silent runtime_only=0 || {
    err "Установщик завершился с ошибкой. Запустите вручную: sudo ${INSTALLER_PATH}"
    exit 1
}

# --- Python wrapper ---
ZED_PYTHON_TOOL="/usr/local/zed/get_python_api.py"
if [ ! -f "${ZED_PYTHON_TOOL}" ]; then
    err "Не найден ${ZED_PYTHON_TOOL}. SDK не установлен корректно."
    exit 1
fi

log "Устанавливаем pyzed через get_python_api.py..."
python3 "${ZED_PYTHON_TOOL}"

log "Проверка..."
python3 - <<'PY' || { err "import pyzed.sl не сработал."; exit 1; }
import pyzed.sl as sl
print("ZED SDK Python OK.")
print(f"SDK version: {sl.Camera.get_sdk_version()}")
devs = sl.Camera.get_device_list()
print(f"Подключено устройств: {len(devs)}")
for d in devs:
    print(f"  - SN {d.serial_number} model {d.camera_model}")
PY

log "Готово."
log "Следующий шаг: docker compose --profile camera-agent up -d camera-agent  (если хочется через Docker)"
log "Или: запуск напрямую python manage.py camera_agent --host 0.0.0.0 --port 8765"
