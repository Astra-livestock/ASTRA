[Русский](../CV.md) | **English**

# Cameras and computer vision

The `apps.cameras`, `apps.cv` and `apps.cv_lab` modules: connecting cameras,
counting animals at a passage, scoring body condition from images, and a lab
for evaluating, training and fine-tuning models.

> **The main limitation.** Off-the-shelf general-purpose models (COCO,
> ImageNet) are not accurate enough for herd counting: animals in a herd
> occlude each other, and every farm has its own camera angles and lighting.
> A camera result is a **preliminary** estimate that the operator confirms or
> corrects (the "raw" and "corrected" values are stored separately). For
> production accuracy the model is fine-tuned on annotated frames from the
> specific farm (section 4).

## 1. Architecture

```
 camera (USB, IP/RTSP, RealSense, ZED 2i, video file)
        │  adapter (apps/cameras/adapters)          ┌── camera agent on a separate machine
        ▼                                           │   (manage.py camera_agent, X-Agent-Token)
 capture session / recording / counting ◄───────────┘
        │  Celery, cv queue
        ▼
 detector (ModelVersion) → IoU tracker → line crossing → counting events
        │                                                   │
        ▼                                                   ▼
 condition scoring (BCS 1–5)                the operator confirms the session result

 CV Lab (cv_lab queue): datasets → annotation → model run → metrics, PDF
        │  training job
        ▼
 celery-trainer (cv_lab_training queue, trainer image): Ultralytics YOLO →
 best.pt → ONNX export → new ModelVersion (draft) → validation → "in production"
```

| Image / service | What it does | Libraries |
|---|---|---|
| `app`: web, celery-default | cameras, recording, inference, counting, metrics, annotation | OpenCV (headless), ONNX Runtime, pycocotools, scikit-learn |
| `trainer`: celery-trainer (`training` profile) | training and fine-tuning | + PyTorch (CPU), Ultralytics |

## 2. Cameras

| Type | Adapter | Requirements |
|---|---|---|
| USB camera (UVC) | `opencv_webcam` | pass the device into the container, or run the agent on the host |
| IP camera | `rtsp` | an RTSP address (a password in the address is masked in logs) |
| Intel RealSense D435/D435i/D455 | `realsense` | `scripts/install_realsense_sdk.sh` / `.ps1` |
| Stereolabs ZED 2i | `zed2i` | `scripts/install_zed_sdk.sh` / `.ps1` (proprietary SDK) |
| Video file | `video_file` | upload in "Video processing" |
| Demo | `mock` | `CAMERA_AGENT_ALLOW_MOCK=true` |

Depth cameras produce a depth map (16-bit PNG, mm) and a point cloud
(PLY/NPY/XYZ). Connection check: `python scripts/camera_check.py`; hardware
and library report: `python manage.py cv_hardware_report`.

**Camera agent.** If the cameras are connected to another computer, run
`python manage.py camera_agent` there; it authenticates with the shared secret
`CAMERA_AGENT_TOKEN` (the `X-Agent-Token` header). An empty token disables the
agent.

**Live recording.** The recording thread runs in the web server process that
accepted the "Start" command. "Stop" and "Cancel" may reach another process: then
they are passed to the owner process through the database, and the owner
finishes the recording (the reply comes when the recording is finished, but no
later than `RECORDING_STOP_WAIT_SEC`). A recording that stopped at its time or
frame limit is finished automatically. If the owner process is restarted (an
update, a server restart, a scheduled gunicorn worker replacement), the recording
gets the "Partial" status with the saved frames or "Failed" with an explanation,
on stop or by the `reconcile_recordings` task within 5 minutes. With S3 storage a
recording is ready only after its files are uploaded and checked; if the upload
fails, the recording page has a "Retry upload" button.

## 3. Counting and condition scoring

- **Passage counting** (`/counting/`): a line is drawn on the frame; the
  detector finds animals, the IoU tracker links them across frames, and a
  crossing of the line in the given direction is counted. Double counting is
  prevented by the minimum track length `CV_DEFAULT_MIN_TRACK_LENGTH` and the
  cooldown `CV_DEFAULT_CROSS_COOLDOWN_FRAMES`. The operator confirms the
  session result: both the "raw" and the "corrected" values are kept.
- **Video processing** (`/video-upload/`): upload a clip (up to
  `CV_VIDEO_MAX_SIZE_MB`; the type is checked by content), counting with
  bounding boxes drawn on the video; difficult frames (low confidence) are set
  aside for annotation.
- **Condition scoring** (`/health/`): a body condition score from 1 to 5 from
  an image; a manual correction by a veterinarian creates a new assessment
  (the history is immutable).

Without an uploaded model a heuristic detector runs — for demonstrating the
interface only.

## 4. CV Lab: training and fine-tuning

The "CV Lab" section is available to the administrator and the farm owner.

### 4.1. Workflow

1. **Dataset.** Import annotations (YOLO, COCO, Pascal VOC, CSV counts),
   extract frames from a video, take camera captures or add difficult frames
   from counting.
2. **Annotate** in the built-in editor (boxes and classes).
3. **Run** a model on the dataset → metrics: mAP@0.5 and mAP@[.5:.95]
   (reference COCOeval), precision/recall, PR and ROC curves, a confusion
   matrix, counting MAE/MAPE, speed; a PDF report.
4. **Train/fine-tune** — a job with `epochs`, `imgsz`, `batch_size`,
   `augment`, `pretrained`. It is executed by `celery-trainer`:
   ```bash
   docker compose --profile training up -d --build celery-trainer
   ```
   Without it, jobs wait in the queue.
5. **Validate** the new version with a run on a separate (non-training)
   dataset.
6. **Promote to production**: the "Mark as reviewed" button on the job page
   (`POST …/promote/` → `validated`; the API also accepts `production`).

### 4.2. What happens during training

- the dataset is exported in YOLO format; **20 % of the frames go to
  validation** (deterministically). With fewer than 5 frames there is no
  separate validation split — the job metrics carry the `val_is_train` flag,
  and such mAP values are inflated;
- base weights: the parent model's `.pt` if it has already been fine-tuned,
  otherwise a pretrained YOLO (`pretrained`, `yolo11n.pt` by default —
  Ultralytics downloads it on the first run; for a server without internet
  access, put the file into `media/cv_lab/ultralytics` and set the path);
- per-epoch metrics (loss, mAP, learning rate) are stored in the database and
  shown on the job page;
- the result is `best.pt` (for the next fine-tuning) and `best.onnx`; a new
  `ModelVersion` with the "Draft" status: `framework=onnx`,
  `output_format=yolo`, class names, the weights path relative to
  `MEDIA_ROOT`. The main image runs it with ONNX Runtime — PyTorch and
  Ultralytics are not needed to use the model. The model is trained on the
  farm's frames and belongs to that farm: other farms on the server do not
  see it. Base models in the registry are shared by all farms.

### 4.3. Data recommendations

- several hundred annotated frames or more from **your own** farm, covering
  different times of day, weather and herd density;
- a validation dataset of frames that were not used in training (other days);
- after a camera changes (position, angle, height), fine-tune again.

## 5. Licenses

| Component | License | Where it is used |
|---|---|---|
| ONNX Runtime | MIT | main image — inference |
| OpenCV | Apache-2.0 | main image |
| pycocotools | BSD-2 | main image — mAP |
| PyTorch, torchvision | BSD-3 | `trainer` image only |
| **Ultralytics YOLO** | **AGPL-3.0** | `trainer` image only |
| Pretrained YOLO weights | AGPL-3.0 (Ultralytics) | downloaded in `trainer` |
| ZED SDK | proprietary (Stereolabs) | installed separately |

The `trainer` image is an internal tool of the farm. If you distribute it or
give third parties network access to the training service, the AGPL-3.0 terms
apply (source code disclosure), or a commercial Ultralytics license is
required. Models trained from YOLO weights inherit the license terms of the
weights. The main application image contains no Ultralytics code.

## 6. Settings (.env)

| Setting | Default | Purpose |
|---|---|---|
| `CAMERA_AGENT_TOKEN` | empty | camera agent secret (empty — the agent is disabled) |
| `CAMERA_AGENT_ALLOW_MOCK` | `true` | demo camera |
| `RECORDING_STOP_WAIT_SEC` | 15 | how long "Stop" waits for the recording to finish when another process runs it |
| `CV_DEFAULT_CONFIDENCE` / `CV_DEFAULT_IOU` | 0.25 / 0.45 | detection and NMS thresholds |
| `CV_DEFAULT_INPUT_SIZE` | 640 | model input size |
| `CV_DEFAULT_MIN_TRACK_LENGTH` | 3 | frames in a track before a crossing counts |
| `CV_DEFAULT_CROSS_COOLDOWN_FRAMES` | 15 | cooldown after a crossing |
| `CV_VIDEO_MAX_SIZE_MB` | 2048 | size limit for videos and dataset archives; shared by the application and nginx (substituted into `nginx/nginx.conf` at startup) — run `docker compose up -d` after changing it |
| `CV_VIDEO_RETENTION_DAYS` | 30 | how long uploaded videos are kept |
| `TRAINER_MEMORY_LIMIT` | `6g` | training container memory |

Model-specific parameters (`input_size`, thresholds, `class_names`,
`output_format`) are set in the model's `config_json` and take precedence.

## 7. Permissions

| Permission | Roles |
|---|---|
| `camera:read`, `cv:read` | all farm roles except the accountant |
| `camera:write`, `cv:write` | administrator, owner, livestock specialist |
| `camera:manage`, `cv:manage` (camera registration, model registry) | administrator, owner |
| `cv_lab:read`, `cv_lab:write` (lab, training) | administrator, owner |
