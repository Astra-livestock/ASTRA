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

### 3.1. Passage counting algorithm

Each frame goes through four steps (`apps/cv/pipelines/counting.py`):

1. **Detection.** The model detector (`ModelVersion`, ONNX Runtime) returns
   boxes with a confidence and a class. Only boxes of the model's
   `keep_classes` (for COCO models, sheep is class 18; empty means all
   classes) with confidence of at least `CV_DEFAULT_CONFIDENCE` (0.25) are kept.
   The model also returns weaker boxes, from `CV_CANDIDATE_SCORE` (0.05): they
   are not counted, but their share signals a possible undercount (section
   3.2). NMS goes from strong to weak boxes, so the set of boxes above the
   working threshold does not change.
2. **Tracking.** A greedy IoU tracker: the detections of a frame are taken in
   order, and each is linked to the free track with the highest IoU above
   `CV_DEFAULT_TRACKER_IOU` (0.3); a detection without a match starts a new
   track. A track not seen for more than `CV_DEFAULT_TRACKER_MAX_MISSING` (5)
   source-video frames is dropped; with `frame_skip` = 3 this means two
   processed frames in a row without a detection. The tracker does not predict motion: if an animal moves
   by more than about half of its box between frames (IoU of consecutive boxes
   below the threshold), the track breaks — use a smaller `frame_skip` for fast
   passages. On the ICAERUS passage (section 4.6), at 4.5 and 3 processed
   frames per second the tracker missed 4–6% and 14–15% of the crossings, so
   the processed rate should be at least about 9 frames per second. The
   default (3) assumes 25–30 fps video.
3. **Zone crossing.** The side of the box centre relative to the line is the
   sign of the cross product; the positive side is to the left of the line
   direction (from point 1 to point 2). A change of side counts as "in" or
   "out" according to `direction`. Instead of a line, a polygon (entering /
   leaving it) or a gate of two lines (`gate`: the crossing is confirmed by
   the second line) can be set.
4. **Double-count protection.** A crossing counts only if the track has
   lived for at least `CV_DEFAULT_MIN_TRACK_LENGTH` (3) processed frames
   (track observations) and more than `CV_DEFAULT_CROSS_COOLDOWN_FRAMES` (15)
   + `MIN_TRACK_LENGTH` source-video frames (about 2 s at 9 fps) have passed
   since the previous counted crossing of the same track.

Units: the frame number used by the tracker and the zone is the frame number
of the source video, so the missing-frame tolerance and the cooldown are set
in time and do not depend on `frame_skip`, while the track length is counted
in processed frames.

All run parameters (detector, threshold, classes, tracker, zone,
`frame_skip`, library versions) are stored in the session (`pipeline_params`)
and shown on its page. If the model weights fail to load, a heuristic
detector runs: the session is marked "demo" (`detector_kind = heuristic`)
instead of being presented as a model result. Such a result cannot be
confirmed unchanged (section 3.2).

### 3.2. Counting session and operator review

```
 draft ──start / video processing──▶ running ──▶ awaiting review
                                                 │       │        │
                                       confirm   │  correct       │ reject (with a reason)
                                                 ▼       ▼        ▼
                                                completed        cancelled
                                                 │ a later correction adds a new journal entry
```

- The camera result is **preliminary** (`raw_count_in/out`). It becomes the
  record only after the reviewer's decision: "Confirm unchanged", "Correct"
  (final values and a reason: false positive, missed, double count,
  occlusion, wrong direction, other) or "Reject". Until then,
  `confirmed_count_in/out` in the API are `null`.
- Each decision is an immutable `CountingCorrection` entry ("before" and
  "after", reason, author, time) plus an entry in the action log. Correcting
  a completed session again adds a new entry; earlier ones stay.
- The status and values of a session cannot be changed with `PATCH` — only
  with the `confirm`, `correct` and `reject` actions
  (`/api/counting-sessions/{id}/…`).
- Four-eyes principle: the farm setting "Camera counts are reviewed by another
  employee" (off by default) prevents the person who ran the count from
  confirming, correcting or rejecting it.
- Every crossing event stores its frame number (`frame_index`) and, for an
  uploaded video, its time from the start of the clip (`video_time_sec`). On
  the session page the time links to the annotated video (or the source
  file) at that moment, so the reviewer can see each counted crossing. The
  same fields are in the API `/api/counting-sessions/{id}/events/` and in the
  CSV report.
- **Possible undercount signal.** A session stores how many boxes passed the
  working threshold and how many stayed between `CV_CANDIDATE_SCORE` and it
  (`pipeline_params.candidates`). If the share of weak candidates is at least
  `CV_UNDERCOUNT_WARN_SHARE` (15%), the review page shows a "Possible
  undercount" warning; the API has `weak_candidate_share` and
  `possible_undercount`. The threshold comes from the experiment (section
  4.6): on the ICAERUS clips, where the count is accurate, the share is
  2.6–9.8%; on AUTH-Sheep, where the model misses most sheep, it is 34–44%.
  The share of low-confidence candidate boxes is an exploratory cue, not a
  validated undercount predictor; it can miss undercounted sessions and
  generate false warnings. It does not reveal extra counted crossings.
  Operator review remains necessary.
- **The model found no animals.** If a trained model returned no boxes at
  all, not even weak ones, the weak-candidate share is undefined and the
  undercount warning cannot fire. The review page therefore shows a separate
  warning, and the API has `no_candidates = true`. An empty result often
  means that the viewing angle, altitude or lighting does not suit the model;
  the reviewer checks the number against the video.
- **Heuristic detector.** A result of the demonstration detector
  (`detector_kind = heuristic`) cannot be confirmed unchanged: there is no
  "Confirm" button, and `POST …/confirm/` returns 400. Only a number the
  reviewer entered after checking the video ("Correct") goes into the
  register, or the result is rejected.

### 3.3. Reconciliation with the herd register

Each session has a count purpose (the `purpose` field):

- **"Full group recount"** (`full_recount`, the default): the whole group
  crosses the line. If a target group is set, the confirmed count is compared
  with its recorded headcount as described below;
- **"Moving part of the group"** (`movement`): only part of the group crosses
  the line, so the result is not reconciled with the headcount; otherwise every
  partial move would produce a false discrepancy. The operator may give an
  expected number (`expected_count`). After confirmation, the session page and
  the API (`expected_difference`) show the difference "confirmed − expected";
  the register and notifications are not affected.

Reconciliation of a full group recount compares the confirmed count with the
group's headcount in the register (animals with the status active, sick or
quarantine — the same rule as in the group list and analytics):

- observed value: for "Into pen" and "Both directions" — in − out; for "Out
  of pen" — out;
- the headcount and the register snapshot (animal IDs and tag numbers) are
  taken **at the recording time** from the history of the animal records, not
  at the time of the decision: the group may have changed between the
  passage and the review of the video. The recording time is entered when a
  video is uploaded (default: upload time); for a live camera it is the
  session start. How many animals entered or left the group in the register
  after the recording is shown as a hint. The history is the register as
  entered by that time: an event entered later with an earlier date is not
  in the snapshot. A later correction recalculates the reconciliation;
- a match gets the status "Matched"; a discrepancy gets "Open" and a
  notification to the owner, administrator and zootechnician;
- **the register is never changed automatically.** A staff member records a
  transfer or culling with the usual events and closes the reconciliation
  ("register updated" with links to those events, "counting error" or
  "accepted") on the "Headcount reconciliations" page.

### 3.4. Review quality

The "Review quality" page (`/review-quality/`, CSV export) shows how many
counts were confirmed unchanged, corrected and rejected; the median and 90th
percentile of the time a count waits for review; the mean size of a
correction; correction reasons; the share of discrepancies with the register;
and a breakdown by model and by detector kind. These are process indicators,
not model accuracy: the reviewer sees the model result, so the correction is
not an independent reference.

### 3.5. Video processing and condition scoring

- **Video processing** (`/video-upload/`): upload a clip (up to
  `CV_VIDEO_MAX_SIZE_MB`; the type is checked by content), counting with
  bounding boxes drawn on the video; the result goes to "Awaiting review".
  Difficult frames (low confidence) are set aside for annotation.
- **Condition scoring** (`/health/`): a body condition score from 1 to 5 from
  an image; a manual correction by a veterinarian creates a new assessment
  (the history is immutable).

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
- training is deterministic: `seed` from the job parameters (0 by default),
  `deterministic=True`; the seed and the dataset fingerprint are recorded in
  the model;
- the job metrics refer to the best epoch — the one whose weights are saved
  as `best.pt` (Ultralytics criterion: 0.1·mAP@0.5 + 0.9·mAP@[.5:.95]), not
  the last one;
- the result is `best.pt` (for the next fine-tuning) and `best.onnx`; a new
  `ModelVersion` with the "Draft" status: `framework=onnx`,
  `output_format=yolo` (for YOLOv10 and YOLO26, which output final boxes
  without NMS, `yolo_end2end`: a `[1, 300, 6]` output, and ASTRA runs no
  NMS), class names, the weights path relative to
  `MEDIA_ROOT`. The main image runs it with ONNX Runtime — PyTorch and
  Ultralytics are not needed to use the model. The model is trained on the
  farm's frames and belongs to that farm: other farms on the server do not
  see it. Base models in the registry are shared by all farms.

### 4.3. Data recommendations

- several hundred annotated frames or more from **your own** farm, covering
  different times of day, weather and herd density;
- a validation dataset of frames that were not used in training (other days);
- after a camera changes (position, angle, height), fine-tune again.

### 4.4. Reproducible model evaluation

**Thresholds.** During evaluation the detector runs with the `eval_conf`
threshold (0.001): mAP and the PR curve are built from the ranking of all
boxes. Precision, recall, F1, the confusion matrix and counts use the
operating threshold `count_conf` (0.25) — the same one used for counting on
the farm. Both thresholds are recorded in the run.

**Classes.** A pretrained COCO model calls a sheep class 18, while the
dataset annotation uses class 0. Run parameters: `keep_classes` (which model
classes take part, e.g. `[18]`), `class_map` (`{"18": 0}`), `gt_keep_classes`
(which annotation classes take part) or `class_agnostic` (compare boxes
only). Without the mapping every box of a COCO model would count as a false
positive.

**Per-image counting.** For each image: the reference M is the image's
`gt_count` or the number of annotated boxes; the prediction P is the number
of model boxes at the operating threshold after the class filter. Metrics:
MAE, RMSE, bias (mean P − M; negative means the model undercounts), MAPE
(images with M > 0 only; the number excluded is reported). Breakdown by image
tags (`tags`, e.g. `altitude_5m`, `dense`, `sparse`).

**Passage counting.** For a `LabCountingGT` with a video, the run's model is
run over the clip again with the same pipeline (tracker + line); no working
sessions are created. Metrics: in/out error, MAE, MAPE, direction accuracy.
A reference taken from operator corrections (`source = operator`) is **not
used** by default (`include_operator_gt` enables it): the reviewer saw the
model result, so comparing against it is circular.

**Reference from tracks.** The `cv_import_mot` command imports a clip with
MOT annotation (CVAT export): images with boxes and tags, and a passage
reference for a given line — the number of tracks whose box centre is on
different sides of the line in their first and last frame. It also reports
two auxiliary errors: the ASTRA zone rule on reference tracks (no detector,
no tracker) and the ASTRA tracker on reference boxes (no detector). They show
how much of the error comes from the tracker and how much from the detector.

```bash
python manage.py cv_import_mot --lab-session <uuid> --dataset-name "ICAERUS 13" \
  --video data/external/icaerus-sheep-gate/depot_zenodo_2_annotations/Videos/crop_23.11.23-13.MP4 \
  --mot data/external/icaerus-sheep-gate/depot_zenodo_2_annotations/MOT1.1/MOT1.1_crop_23.11.23-13.zip \
  --line 0,540,1440,540 --tag altitude_5m --dense-threshold 30 --report import-13.json
```

**Synthetic reference.** `scripts/generate_sample_video.py` writes
`<video>.gt.json` next to the clip: the line, every crossing and the totals.
The reference is computed from the same coordinates the frames are drawn
from, so it is exact by construction; the whole chain "video → count →
review → reconciliation" is tested on it.

**Run provenance** (`summary_json.provenance`): SHA-256 of the weights file,
a dataset fingerprint (SHA-256 of images, tags and boxes), parameters and
thresholds, class policy, ASTRA and library versions, CPU, memory, GPU.

**Comparison and materials.** On the "Runs" page select several completed
runs of one dataset → "Compare selected": summary metrics, a paired
comparison with the first run (on how many images the error is lower, equal,
higher) and MAE by tag. "Download materials (ZIP)": `manifest.json`
(provenance of every run), `summary.csv`, `comparison.json`,
`runs/<id>/per_image.csv` and all metrics as JSON. API:
`GET /api/cv/lab/runs/compare/?runs=…`, `GET /api/cv/lab/runs/export/?runs=…`.

**Without the interface** — one command, synchronous, same parameters for
every model:

```bash
python manage.py cv_evaluate --dataset <uuid> --model <uuid-1> --model <uuid-2> \
  --params '{"keep_classes": [18], "class_map": {"18": 0}, "count_conf": 0.25}' \
  --seed 0 --out evaluation.zip
```

### 4.5. YOLO11 experiment on the open ICAERUS dataset

A reproducible experiment: pretrained YOLO11n and YOLO11s (COCO, class
`sheep` = 18) against the same models fine-tuned on the ICAERUS clips
(`docs/en/DATASETS.md`, section 1). Script: `scripts/experiment_icaerus.py`.

**Split by video:** training on clips 8 and 10 (423 frames), validation and
best-epoch selection on clip 12 (99 frames), testing on clip 13 (117 frames).
All metrics come from clip 13 only.

**What runs where.** Training and ONNX export run on a GPU (NVIDIA RTX 3070,
CUDA 12.6) in the research container `scripts/experiment_gpu.Dockerfile`
(PyTorch 2.7.1, Ultralytics 8.3.253), which is not shipped. Inference and
every metric run on ONNX Runtime on the CPU, as in the shipped system; the
reported latencies are CPU latencies too. The training device is recorded in
`train.json` and `export.json`, the evaluation device in `manifest.json`.

**Steps:**

```bash
python scripts/fetch_eval_datasets.py
# one dataset per clip 8, 10, 12, 13 (line y = 540)
python manage.py cv_import_mot --video … --mot … --line 0,540,1440,540
python scripts/experiment_icaerus.py export-yolo --out data/experiments/icaerus/yolo

docker build -f scripts/experiment_gpu.Dockerfile -t astra-experiment-gpu .
docker run --rm --gpus all --shm-size=4g -v "$PWD:/work" -w /work astra-experiment-gpu \
  python scripts/experiment_icaerus.py export-onnx --weights data/models/yolo11n.pt \
    --imgsz 1280 --out data/experiments/icaerus/pretrained-yolo11n-1280
docker run --rm --gpus all --shm-size=4g -v "$PWD:/work" -w /work astra-experiment-gpu \
  python scripts/experiment_icaerus.py train --weights data/models/yolo11n.pt \
    --data data/experiments/icaerus/yolo/data.yaml \
    --out data/experiments/icaerus/finetuned-yolo11n-1280 \
    --epochs 50 --imgsz 1280 --batch 4 --seed 0

# pretrained: keep COCO class 18 only
python scripts/experiment_icaerus.py register \
  --onnx data/experiments/icaerus/pretrained-yolo11n-1280/model.onnx \
  --name "yolo11n COCO" --version pretrained-1280 --keep-classes 18
# fine-tuned: the single class sheep = 0
python scripts/experiment_icaerus.py register \
  --onnx data/experiments/icaerus/finetuned-yolo11n-1280/onnx/model.onnx \
  --name "yolo11n ICAERUS" --version finetuned-1280

python manage.py cv_evaluate --dataset <clip 13> --model <pretrained> \
  --params '{"keep_classes":[18],"class_map":{"18":0},"zone_config":{"line":[[0,540],[1440,540]]},"direction_mode":"into_pen"}' \
  --out eval-pretrained-v13.zip
python manage.py cv_evaluate --dataset <clip 13> --model <fine-tuned> \
  --params '{"zone_config":{"line":[[0,540],[1440,540]]},"direction_mode":"into_pen"}' \
  --out eval-finetuned-v13.zip
```

**Parameters:** 1280 × 1280 input (the main one; the median box width is
37–61 px in a 1440-pixel-wide frame) and 640 for comparison; mAP at a 0.001
threshold, precision, recall and per-frame counting at the 0.25 working
threshold; NMS IoU 0.45; tracker and line at their defaults (section 3.1).
Training: 50 epochs, batch 4, seed 0, `deterministic=True`, best epoch by the
Ultralytics fitness (0.1 · mAP@0.5 + 0.9 · mAP@0.5:0.95 on validation).

**Output:** a ZIP per group of models (`manifest.json` with weight SHA-256,
dataset fingerprint, parameters and hardware; `summary.csv`;
`per_image.csv`; comparison with the first model) and each model's
`train.json` / `export.json`. The paper's figures come from these files
only. Passage counting is reported separately for "in" and "out":
`mae_total` adds up crossings in both directions.

**Results on clip 13** (117 frames, 4,024 boxes, 46 "in" crossings, 0
"out"; CPU: AMD Ryzen, 6 cores / 12 threads, ONNX Runtime 1.22.1):

| Model | Input | Per-frame MAE | MAPE, % | P | R | mAP@0.5 | mAP@0.5:0.95 | Passage in/out | Latency p50, ms |
|---|---|---|---|---|---|---|---|---|---|
| YOLO11n COCO | 640 | 32.32 | 93.6 | 0.728 | 0.044 | 0.376 | 0.154 | 7 / 0 | 52 |
| YOLO11n COCO | 1280 | 26.87 | 80.1 | 0.790 | 0.173 | 0.598 | 0.267 | 6 / 0 | 180 |
| YOLO11s COCO | 1280 | 5.31 | 15.5 | 0.888 | 0.751 | 0.850 | 0.435 | 44 / 0 | 380 |
| YOLO11n fine-tuned | 1280 | 1.14 | 3.4 | 0.977 | 0.957 | 0.968 | 0.680 | 46 / 0 | 179 |
| YOLO11s fine-tuned | 1280 | 1.57 | 4.4 | 0.977 | 0.939 | 0.956 | 0.675 | 44 / 0 | 352 |

Best epochs: YOLO11n, epoch 23 (validation mAP@0.5 0.993, mAP@0.5:0.95
0.866); YOLO11s, epoch 42 (0.993 and 0.887). Upper bounds on the same clip:
the line rule on the ground-truth tracks gives 45 "in", and so does the ASTRA
tracker on the ground-truth boxes: ground-truth track 35 crosses the line
between the first and second frames of the clip and is shorter than three
observations, so the double-count guard does not count it. There is only one test clip, so the exact
passage count is a single observation, not an accuracy estimate.

**Cross-dataset evaluation on AUTH-Sheep** (`docs/en/DATASETS.md`,
section 2). Import: 50 frames from each of the four videos, seed 0, frames
downscaled to 1920 on the long side (the model input is 1280 anyway), target
class `sheep`; frames with annotated goats or horses get the `other_species`
tag:

```bash
python manage.py cv_import_coco_video --lab-session <uuid> --dataset-name "AUTH-Sheep sample s0" \
  --video data/external/auth-sheep/video1.mp4 --coco data/external/auth-sheep/video1_annotations_hbb.json \
  --sample 50 --seed 0 --max-side 1920 --tag video1
# videos 2–4: --dataset <dataset uuid> … --tag video2 and so on
```

200 frames, 3,604 sheep boxes, 150 frames with other species:

| Model | Per-frame MAE | MAPE, % | P | R | mAP@0.5 | mAP@0.5:0.95 |
|---|---|---|---|---|---|---|
| YOLO11n COCO 640 | 17.46 | 96.4 | 0.894 | 0.028 | 0.100 | 0.026 |
| YOLO11n COCO 1280 | 17.29 | 95.2 | 0.741 | 0.030 | 0.159 | 0.036 |
| YOLO11s COCO 1280 | 16.67 | 91.5 | 0.715 | 0.054 | 0.204 | 0.043 |
| YOLO11n fine-tuned 1280 | 13.07 | 71.9 | 0.502 | 0.138 | 0.167 | 0.028 |
| YOLO11s fine-tuned 1280 | 15.54 | 85.5 | 0.532 | 0.074 | 0.096 | 0.018 |

No model transfers to this dataset: fine-tuning on ICAERUS (sheep in a
passage, ~50 px) barely helps on a pasture where the sheep are larger and
the scene differs. AUTH-Sheep boxes are axis-aligned boxes around rotated
ones (`annotations_hbb.json`) and are noticeably wider than the animal, so
P, R and mAP are underestimated by construction; the per-frame count error
does not depend on this. The practical conclusion: fine-tune the model on
frames from your own camera and review the count (section 3.2).

### 4.6. Leave-one-video-out validation and counting ablations

**Leave-one-video-out (LOVO) validation.** Each of the four ICAERUS clips
becomes the test clip in turn: validation is the previous clip in the cycle
8 → 10 → 12 → 13, training is the other two
(`experiment_icaerus.py export-yolo --fold <clip>`; fold 13 is the main
split of section 4.5). Training and evaluation parameters are those of
section 4.5.

```bash
python scripts/experiment_icaerus.py export-yolo --fold 8 --out data/experiments/icaerus/lovo/fold8/yolo
# training as in section 4.5, --data …/lovo/fold8/yolo/data.yaml
python scripts/experiment_icaerus.py register --onnx …/onnx/model.onnx   --name "yolo11n ICAERUS" --version finetuned-1280-fold8 --dataset "ICAERUS crop_23.11.23-8"
python manage.py cv_evaluate --dataset <clip 8> --model <fold model>   --params '{"zone_config":{"line":[[0,540],[1440,540]]},"direction_mode":"into_pen"}'   --out data/experiments/icaerus/lovo/eval-finetuned-n-v8.zip
python scripts/experiment_lovo_table.py   # summary lovo_summary.csv / .json
```

**Ablations on the same detections** (`scripts/experiment_passage.py`). The
model runs once per frame and boxes from 0.05 are cached in JSON; from this
cache the script computes the passage count at frame steps 1, 2 and 3 (9,
4.5 and 3 fps) for the ASTRA tracker and ByteTrack (`supervision` 0.25.1,
MIT; not part of the product, installed separately with `--no-deps
--target`), and the undercount signal. Cache check: step 1 with the ASTRA
tracker gives the same 46/0 on clip 13 as `cv_evaluate`.

**Results** (the test clip of each fold, 160 crossings in total):

| Model | Per-frame MAE (mean ± SD) | MAPE, % | mAP@0.5 | Sum of absolute passage-total differences, step 1 | step 2 | step 3 |
|---|---|---|---|---|---|---|
| YOLO11n fine-tuned | 1.45 ± 0.31 | 7.3 ± 3.6 | 0.973 ± 0.009 | 1 | 9 | 24 |
| YOLO11s fine-tuned | 1.55 ± 0.49 | 7.9 ± 5.1 | 0.971 ± 0.023 | 2 | 6 | 23 |

The metric is the sum of |predicted − reference| over four clips (160
reference crossings). Individual crossing events were not matched.
ByteTrack on the same boxes gives 2 / 8 / 19 (YOLO11n) and 2 / 8 / 20
(YOLO11s). Conclusion: at the full frame rate the passage count is almost
exact on every clip and the two tracking configurations have similar
aggregate errors; at 4.5 and 3 fps the
ASTRA tracker undercounts more than ByteTrack (up to 15% of crossings at
3 fps). These figures were obtained after the tracker fix in the release
after 2.2.0 (CHANGELOG): before it, a new track received two centres in its
first frame, and a crossing was counted one observation early. Latencies from the LOVO runs are not
used: evaluation ran on the same PC while training was in progress.

**Undercount signal** (section 3.2): the share of weak candidates
(0.05–0.25) in a session is 2.6–9.8% on the ICAERUS clips and 34% (YOLO11n)
and 44% (YOLO11s) on AUTH-Sheep, where the model undercounts by 13–16 sheep
per frame on average. On individual ICAERUS frames the share separates
frames undercounted by more than two sheep with ROC AUC 0.68–0.97. Hence the
15% warning threshold; it was chosen on two datasets and needs checking on
your own data.

### 4.7. Comparison of YOLO generations and external datasets

**Models.** The five generations most often used in animal-counting work,
each in sizes n, s and m: YOLOv5u, YOLOv8, YOLOv10, YOLO11 and YOLO26 (COCO
weights from Ultralytics releases; checksums in `docs/en/DATASETS.md`,
section 8). All 15 models are trained with one Ultralytics version (the
`scripts/experiment_gpu.Dockerfile` image, 8.4.200) under one protocol:
the leave-one-video-out folds of section 4.6, input 1280, 50 epochs, batch 2
(so that m models fit into 8 GB of video memory; Ultralytics accumulates
gradients up to the nominal batch of 64), seed 0, deterministic mode, best
epoch by fitness on the fold's validation clip. YOLOv10 and YOLO26 are
exported without NMS (`output_format = yolo_end2end`), the others with NMS in
ASTRA.

**Evaluation data.** The test clip of each fold (per-frame and passage
counting) and external datasets not used for training: AUTH-Sheep (200
pasture frames, section 4.5), ICAERUS "sheep in various conditions" (nadir
and angled images) and ICAERUS "goats" (five flights) (`docs/en/DATASETS.md`,
sections 3 and 4; loaded with `scripts/import_icaerus_images.py`). The
pretrained COCO models (class 18) are evaluated on clip 13 and the external
datasets.

**Passage.** On the box cache (section 4.6): frame steps 1, 2 and 3 and three
trackers: the ASTRA tracker as shipped, the same tracker with its
missing-frame tolerance multiplied by the step (`astra_iou_scaled`: at step 3
a track survives the same 5 missed processed frames instead of 2), and
ByteTrack.

**Undercount signal on new data.** The 15% threshold is not re-tuned: for
every model × dataset pair we check whether the warning (weak-box share
≥ 15%) coincides with an undercount of the dataset (the model counted fewer
than 90% of the reference animals), and per frame the ROC AUC of the
weak-box share for frames undercounted by more than two animals.

**Latency** is measured separately (`scripts/experiment_latency.py`) on an
idle PC: 100 frames of clip 13 after 10 warm-up frames, a full call of the
ASTRA detector; latencies from the ZIP files of these runs are not used.

```bash
# train one model for one fold (GPU), then register and evaluate it (CPU)
python scripts/experiment_icaerus.py train --weights data/models/yolov8s.pt \
    --data data/experiments/icaerus/lovo/fold8/yolo/data.yaml \
    --out data/experiments/gen/fold8/yolov8s-1280 --epochs 50 --imgsz 1280 --batch 2 --seed 0
python scripts/experiment_icaerus.py register --onnx data/experiments/gen/fold8/yolov8s-1280/onnx/model.onnx \
    --name "yolov8s ICAERUS" --version u84-fold8 --dataset "ICAERUS crop_23.11.23-8"
python manage.py cv_evaluate --dataset <dataset> --model <model> --out data/experiments/gen/fold8/yolov8s-1280/ext-sc-nadir.zip
python scripts/experiment_generations.py   # summary in data/experiments/gen/summary/
python scripts/experiment_latency.py --model "yolov8s ICAERUS:u84-fold13" --video <clip 13> --out latency.json
```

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
| `CV_CANDIDATE_SCORE` / `CV_UNDERCOUNT_WARN_SHARE` | 0.05 / 0.15 | confidence from which the model returns weak candidates; share of weak candidates from which "Possible undercount" is shown |
| `CV_DEFAULT_INPUT_SIZE` | 640 | model input size |
| `CV_DEFAULT_TRACKER_IOU` / `CV_DEFAULT_TRACKER_MAX_MISSING` | 0.3 / 5 | IoU threshold for linking a detection to a track; how many source-video frames a track lives without a detection |
| `CV_DEFAULT_MIN_TRACK_LENGTH` | 3 | processed frames in a track before a crossing counts |
| `CV_DEFAULT_CROSS_COOLDOWN_FRAMES` | 15 | cooldown after a crossing, source-video frames |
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

Confirming, correcting and rejecting a count requires `cv:write`; closing a
headcount reconciliation additionally requires `transfer:write`.
