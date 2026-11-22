# Исследовательская среда для обучения на GPU (NVIDIA, CUDA 12.6).
# Не входит в поставку: рабочий образ trainer — CPU-сборка PyTorch.
# Версия Ultralytics — та же, что в requirements-training.txt.
#
#   docker build -f scripts/experiment_gpu.Dockerfile -t astra-experiment-gpu .
#   docker run --rm --gpus all --shm-size=4g -v "$PWD:/work" -w /work astra-experiment-gpu \
#     python scripts/experiment_icaerus.py train --weights data/models/yolo11n.pt \
#       --data data/experiments/icaerus/yolo/data.yaml --out data/experiments/icaerus/train-yolo11n
FROM pytorch/pytorch:2.7.1-cuda12.6-cudnn9-runtime
# 8.4: YOLO26; в одной версии обучаются все сравниваемые поколения (YOLOv5u, v8, v10, 11, 26).
RUN pip install --no-cache-dir "ultralytics==8.4.200" "onnx==1.23.2" "onnxslim==0.1.99" \
    && apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*
ENV YOLO_CONFIG_DIR=/tmp/Ultralytics
