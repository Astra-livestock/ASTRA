[Русский](../DATASETS.md) | **English**

# Open evaluation datasets

The sheep counting experiment (detector → tracker → line crossing, see
[CV.md](CV.md)) is evaluated on open datasets with known authors and a known
licence. This page records where the data come from, what they actually
contain, how we use them and what we change. Everything said about the
content was established by inspecting the downloaded files, not only from
the Zenodo descriptions.

## Getting the data

```bash
python scripts/fetch_eval_datasets.py                         # all datasets, ~11 GB
python scripts/fetch_eval_datasets.py --dataset icaerus-sheep-gate
python scripts/fetch_eval_datasets.py --verify-only           # offline check
```

The script takes the file links from the Zenodo API by record number, checks
the DOI, the licence and the MD5 of every file against checksums pinned in the
script itself, prints SHA-256 and extracts the archives (nested ones
included) into `data/external/<dataset>/`. It writes `SOURCE.json` next to
them with the DOI, licence, download date and checksums. `data/external/` is
not tracked by git: the data are not redistributed with the repository, every
user downloads them.

| Dataset (`--dataset`) | Zenodo | Licence | Size | Videos | Boxes |
|---|---|---|---|---|---|
| `icaerus-sheep-gate` | [10.5281/zenodo.12094356](https://doi.org/10.5281/zenodo.12094356) | CC BY 4.0 | 157.8 MB | 4 (1440×1080, 9 fps) | 14,365 |
| `auth-sheep` | [10.5281/zenodo.17486513](https://doi.org/10.5281/zenodo.17486513) | CC BY 4.0 | 2.33 GB | 4 (3840×2160, 29.97 fps) | 152,837 |
| `icaerus-sheep-conditions` | [10.5281/zenodo.18889623](https://doi.org/10.5281/zenodo.18889623) | CC BY 4.0 | 8.43 GB | — (809 images) | 3,188 used |
| `icaerus-goats` | [10.5281/zenodo.14929694](https://doi.org/10.5281/zenodo.14929694) | CC BY 4.0 | 176.7 MB | 5 flights (287 images) | 3,501 |

## 1. ICAERUS: sheep passing through a gate

| | |
|---|---|
| Title | Drone videos and their annotations of passing sheep (for counting purpose), v1 |
| Authors | Helary L., Okoye K. N., Kolodziejczyk M., Schewe J., Philip L., Nicolas E., Lebreton A. |
| Organisation | Institut de l'Elevage (IDELE), France |
| Funding | Horizon 2020 / Horizon Europe, ICAERUS project, grant No. 101060643 |
| Published | Zenodo, 18 June 2024; DOI [10.5281/zenodo.12094356](https://doi.org/10.5281/zenodo.12094356) (concept DOI 10.5281/zenodo.12094355) |
| Licence | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/): use and modification are allowed; credit to the authors, a link to the licence and an indication of changes are required |
| Downloaded | 19 November 2026 |
| File | `Sheep_video_annotations_datasets.zip`, 157,760,285 bytes |
| MD5 | `1ec2048d4975f5d68e04c3229cb03d40` |
| SHA-256 | `fb2dee620a56cdfcd3effc7344940d2acb753e345816465325ff082cca504fb3` |

### Actual content

The archive extracts into `depot_zenodo_2_annotations/`:

- `Videos/crop_23.11.23-{8,10,12,13}.MP4` — four clips from a DJI Mavic 3T
  (wide camera), 1440×1080, 9 fps. They are trimmed and frame-decimated
  versions of clips from dataset 10.5281/zenodo.10400302;
- `MOT1.1/MOT1.1_crop_23.11.23-NN.zip` → `gt/gt.txt`, `gt/labels.txt` —
  MOT 1.1 annotations (CVAT export);
- `YOLO1.1/YOLO1.1_crop_23.11.23-NN.zip` → `obj_train_data/frame_NNNNNN.txt`,
  `obj.names`, `obj.data`, `train.txt` — the same boxes in YOLO (Darknet)
  format;
- `summary.xlsx` — flight height and distance to the gate per clip;
- `zenodo_annotated_dataset.txt` — dataset description.

| Clip | Height, m | To gate, m | Frames | Duration | Track IDs | Boxes | Boxes per frame (median / max) |
|---|---|---|---|---|---|---|---|
| crop_23.11.23-8 | 10 | 10 | 126 | 14 s | 47 | 3,876 | 32.5 / 47 |
| crop_23.11.23-10 | 10 | 5 | 297 | 33 s | 45 | 4,509 | 16 / 21 |
| crop_23.11.23-12 | 10 | 0 | 99 | 11 s | 47 | 1,956 | 23 / 29 |
| crop_23.11.23-13 | 5 | 5 | 117 | 13 s | 47 | 4,024 | 36 / 46 |
| **Total** | | | **639** | **71 s** | **186** | **14,365** | |

What was checked:

- **There is a single class, `sheep`.** The Zenodo description and
  `zenodo_annotated_dataset.txt` say "annotations of cows"; this is a
  copy-paste leftover from an earlier cattle dataset: `labels.txt` and
  `obj.names` contain only `sheep`, and every MOT row has `class_id = 1`.
- **MOT format:** `frame, track_id, x, y, w, h, not_ignored, class_id,
  visibility`; pixel coordinates in the 1440×1080 frame, top-left corner of
  the box; frames are numbered from 1 (YOLO files start at `frame_000000`).
  `not_ignored` is 1 for all rows. `visibility` is 0 or 1 (in a CVAT export
  it is the inverse of the "occluded" flag); the share of zeros is 76 % in
  clip 8, 16 % in 10, 0 % in 12 and 91 % in 13, so we do not use it as a
  degree of visibility.
- **Track IDs are present and continuous:** every frame of every clip is
  annotated, no track has missing frames, IDs are unique within a clip
  (1…45–47). MOT and YOLO match box for box (14,365 = 14,365), which also
  equals the number on the Zenodo page.
- **There is no crossing ground truth in the dataset:** neither the position
  of the gate or a line in the frame nor the number of animals that passed.
  It has to be derived from the tracks. All animals move from top to bottom
  (median y of the box centre: 40–389 px at track start, 1025–1063 px at
  track end); reverse crossings are almost absent. The number of tracks
  crossing a horizontal line downwards depends on where the line is:

  | Clip | y = 270 | y = 540 | y = 810 | Did not cross y = 540 |
  |---|---|---|---|---|
  | 8 | 15 | 35 | 43 | 12 |
  | 10 | 37 (39 down, 2 up) | 41 | 43 | 4 |
  | 12 | 43 | 38 | 30 | 9 |
  | 13 | 42 | 46 | 40 | 1 |

  The ground truth is therefore fixed together with the line: the line
  position per clip is set in the experiment script, the ground truth is the
  number of IDs whose box centre crosses the line (taking direction into
  account), and both are published with the results.

### Reference

> Helary, L.; Okoye, K.N.; Kolodziejczyk, M.; Schewe, J.; Philip, L.;
> Nicolas, E.; Lebreton, A. *Drone Videos and Their Annotations of Passing
> Sheep (for Counting Purpose)* [Data set]; Zenodo, 2024.
> https://doi.org/10.5281/zenodo.12094356. Licensed under CC BY 4.0.

## 2. AUTH-Sheep: sheep from a UAV, detection and tracking

| | |
|---|---|
| Title | AUTHSheep (in the paper: AUTH-Sheep: An Annotated Video Dataset for Detection and Tracking of Sheep in UAV Imagery) |
| Authors | Doll O., Loos A. |
| Organisation | Fraunhofer Institute for Digital Media Technology (IDMT), Germany |
| Funding | Horizon Europe, SPADE project, grant No. 101060778 |
| Published | Zenodo, DOI [10.5281/zenodo.17486513](https://doi.org/10.5281/zenodo.17486513) (publication date in the record: 4 September 2024; record created 30 October 2025). Paper: CamTrap 2024, CEUR-WS Vol-3786, pp. 57–70 |
| Licence | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), same requirements |
| Downloaded | 19 November 2026 |
| Authors' code | https://github.com/idmt-odoll/AUTH-Sheep |

**Two Zenodo records.** The README of the authors' repository points to an
earlier record, [10.5281/zenodo.13843376](https://doi.org/10.5281/zenodo.13843376)
(26 September 2024). All 17 data files are byte-identical in both records
(the MD5 checksums match); the earlier record additionally holds the paper
PDF. We download from 17486513 and cite the version 1.0 record, 13843376,
which the authors' repository and paper point to; the identical files are
noted next to the citation.

| File | Bytes | MD5 |
|---|---|---|
| `ReadMe.txt` | 750 | `d66e74f0c97c86502ad21aaa1aa1ef29` |
| `video1.mp4` | 501,744,798 | `df80976b22d869394d823bbaf68d736b` |
| `video2.mp4` | 389,283,871 | `81a856d8ad6ac526357459e29262cc80` |
| `video3.mp4` | 588,343,143 | `274b21033973e0b8ea81e8a473bd934d` |
| `video4.mp4` | 751,196,355 | `b7765c5fe6e3c0d0c259caf2a5d294c3` |
| `videoN_instances_default.json`, `videoN_annotations_hbb.json`, `videoN_annotations_obb.json` | 4–14 MB | in the script and in `SOURCE.json` |

SHA-256 of every file is in `data/external/auth-sheep/SOURCE.json` (written
by the script), e.g. `video1.mp4` —
`7a0eaa34f1ebb156c63a51578112bc24b0673787ba1020940885fd0ea7faf8f9`.

### Actual content

| Video | Frames | Duration | Classes (boxes) | Track IDs: sheep / all | Median sheep box, px |
|---|---|---|---|---|---|
| video1 | 1,198 | 40 s | sheep 20,814, human 522 | 19 / 27 | 134×88 |
| video2 | 929 | 31 s | sheep 16,509, goat 13,261, human 1,638 | 19 / 41 | 136×62 |
| video3 | 1,406 | 47 s | sheep 26,598, goat 19,984, human 62 | 19 / 37 | 232×141 |
| video4 | 1,795 | 60 s | sheep 31,612, horse 11,435, human 10,402 | 19 / 34 | 45×93 |
| **Total** | **5,328** | **2 min 58 s** | **152,837** | | |

What was checked:

- Video is 3840×2160 at 29.97 fps; every frame is annotated (the number of
  COCO images equals the number of video frames).
- The format is COCO. `instances_default.json` is a CVAT export: every box
  has the attributes `track_id`, `rotation`, `occluded`, `keyframe`; `bbox`
  is axis-aligned and the rotation angle is stored separately.
  `annotations_hbb.json` and `annotations_obb.json` hold the same 152,837
  objects without attributes (axis-aligned boxes, and oriented boxes as
  `segmentation` polygons). Contrary to `ReadMe.txt` ("annotated sheep"),
  they contain all classes, not only sheep.
- Track IDs are unique within a video and are not shared between classes;
  according to the authors' README, IDs persist through occlusion and
  re-entry into the frame. Each video has 19 sheep, most of them in view
  nearly all the time.
- **No crossing ground truth, and a different scenario:** this is a flock on
  pasture, not animals passing through a gate. The dataset is suitable for
  evaluating detection and counting individuals (unique IDs, objects per
  frame), but not for counting at a passage.

### Reference

> Doll, O.; Loos, A. AUTH-Sheep: An Annotated Video Dataset for Detection and
> Tracking of Sheep in UAV Imagery. In *Proceedings of the 4th International
> Workshop on Camera Traps, AI, and Ecology (CamTrap 2024)*, Hagenberg,
> Austria, 5–6 September 2024; CEUR Workshop Proceedings, Vol. 3786,
> pp. 57–70. https://ceur-ws.org/Vol-3786/paper6.pdf
>
> Doll, O.; Loos, A. *AUTH-Sheep: An Annotated Video Dataset for Detection and
> Tracking of Sheep in UAV Imagery* [Data set], Version 1.0; Zenodo, 2024.
> https://doi.org/10.5281/zenodo.13843376. Licensed under CC BY 4.0. The same
> files (identical MD5) are in https://doi.org/10.5281/zenodo.17486513.

## 3. ICAERUS: sheep in various conditions (images)

| | |
|---|---|
| Title | Drone images and their annotations of sheep in various conditions (for computer vision purpose) |
| Authors | Lebreton A., de Brito A., Blaise E., Jegorel T., Goin L., Grisot P.-G., Nicolas E., Helary L. |
| Organisations | Institut de l'Elevage, Campus Pyrénées Comminges, Ferme de Carmejane (France) |
| Funding | Horizon Europe, ICAERUS project, grant No. 101060643 |
| Publication | Zenodo, DOI [10.5281/zenodo.18889623](https://doi.org/10.5281/zenodo.18889623), 6 March 2026 |
| Licence | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) |
| File | `dataset_11_images_avec_annotations.zip`, 8,432,951,071 bytes, MD5 `e4db4bf43c04754e3a1778421c1a06ce` |

### Actual content

- `all/`: 809 UAV images taken in 2022–2025 on several farms, with 770 YOLO
  label files (one class, sheep). No image is from 23 November 2023, the day
  the videos of section 1 were recorded, so there is no overlap with the
  training data.
- The authors' test subset `test/Nadir_and_oblique`: 479 images, of which
  428 were taken straight down (the same images as `test/Nadir_only`) and 51
  at an angle. One angled image has no label file: there are no sheep in it.
- **We use only the authors' test subset**, in two parts: nadir images
  (428 frames, 2,906 boxes) and angled images (51 frames, 282 boxes). This
  tests the detector and the per-frame count on other farms, in other seasons
  and at other flight altitudes; there is no passage ground truth here.

### Reference

> Lebreton, A.; de Brito, A.; Blaise, E.; Jegorel, T.; Goin, L.; Grisot,
> P.-G.; Nicolas, E.; Helary, L. *Drone Images and Their Annotations of Sheep
> in Various Conditions (for Computer Vision Purpose)* [Data set]; Zenodo,
> 2026. https://doi.org/10.5281/zenodo.18889623. Licensed under CC BY 4.0.

## 4. ICAERUS: goats (images)

| | |
|---|---|
| Title | Drone images and their annotations of goats/small ruminants (for computer vision purpose) |
| Authors | Lebreton A., Duval L., Depuille L., Nicolas E., Helary L. |
| Organisation | Institut de l'Elevage (France) |
| Funding | Horizon Europe, ICAERUS project, grant No. 101060643 |
| Publication | Zenodo, DOI [10.5281/zenodo.14929694](https://doi.org/10.5281/zenodo.14929694), 26 February 2025 |
| Licence | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) |
| File | `Annotated_Goat_Dataset.zip`, 176,728,327 bytes, MD5 `fc74c9d9e4eeb54134876e3b04c86fa5` |

### Actual content

One goat farm (Pradel, Ardèche), five flights on 22–23 May 2024; images and
YOLO labels exported from CVAT in nested archives (`obj_train_data`), next to
the source videos and a dataset description.

| Flight | Frames | Boxes | Frames without goats |
|---|---|---|---|
| `CUT_DJI_20240522155342_0001_V` | 100 | 941 | 6 |
| `CUT_DJI_20240522175232_0005_V` | 85 | 1,164 | 0 |
| `CUT_DJI_20240523085723_0001_V` | 76 | 605 | 10 |
| `CUT_oblique_DJI_20240522173449_0002_V` (angled) | 16 | 337 | 4 |
| `DJI_20240522152825_0003_V` | 10 | 454 | 0 |
| **Total** | **287** | **3,501** | **20** |

The record description gives 2,790 boxes; the label files contain 3,501, and
the evaluation uses what is in the files. Goats are a different species: the
dataset shows whether a detector trained on sheep transfers to small
ruminants of another breed and coat colour, not how accurate it is for sheep.

### Reference

> Lebreton, A.; Duval, L.; Depuille, L.; Nicolas, E.; Helary, L. *Drone
> Images and Their Annotations of Goats/Small Ruminants (for Computer Vision
> Purpose)* [Data set]; Zenodo, 2025. https://doi.org/10.5281/zenodo.14929694.
> Licensed under CC BY 4.0.

## 5. How we use them

- **Splits are by video, not by frame.** Neighbouring frames of a clip are
  nearly identical, and a random frame split would inflate the metrics. A
  video used for metrics takes no part in training or threshold tuning.
- **ICAERUS is for detector fine-tuning and for detector and counting
  evaluation.** The split is fixed in `scripts/experiment_icaerus.py`:
  training on clips 8 and 10, validation (best-epoch selection) on clip 12,
  testing on clip 13. All frames of each clip are used, with no sampling.
  The crossing ground truth is derived from the MOT tracks for a fixed line
  on all four clips (section 1); the paper's metrics come from clip 13 only.
- **AUTH-Sheep is for cross-dataset evaluation.** 50 frames per video,
  sampled uniformly at random with seed 0 (`manage.py cv_import_coco_video`;
  the frame numbers are in the import report); they take no part in
  training. Results in `docs/en/CV.md`, section 4.5.
- **ICAERUS images (sections 3 and 4) are an external check.** They are
  loaded into the CV lab by `scripts/import_icaerus_images.py`: images are
  downscaled to 1920 px on the long side, the YOLO labels are unchanged (they
  are normalised), and a frame without a label file gets an empty label file,
  since it has no animals. Each subset and each flight is a separate dataset;
  none of them is used for training.
- **Classes.** The target class is `sheep`. AUTH-Sheep goats, horses and
  humans are not relabelled as sheep: they stay separate classes or are
  excluded from counting, and the results say so explicitly.

## 6. What we change

Source files are not modified (checksums are verified on every run). All
changes are derived data, which are not part of the repository and are
listed in the article as CC BY 4.0 requires:

- extracting individual frames from the videos (and, for AUTH-Sheep,
  downscaling for training); downscaling the ICAERUS images (sections 3
  and 4) to 1920 px on the long side;
- converting the COCO and MOT annotations into the format needed for
  training and evaluation, with class selection;
- deriving the crossing ground truth from the ICAERUS tracks for the chosen
  line.

## 7. Rejected sources

| Source | Why it is not used |
|---|---|
| Kaggle "Sheep Detection" | The origin of the images is not stated: it is unknown who took them, where, and whether the uploader holds the rights, so the licence on the page guarantees nothing |
| Zenodo [10.5281/zenodo.18889878](https://doi.org/10.5281/zenodo.18889878) (ICAERUS, clips for testing a counting pipeline) | 23.3 GB of video without annotations and without a ground-truth animal count — nothing to compare against for a quantitative evaluation |
| Roboflow Universe (including SheepCounter) | The licence is set by the uploader, and the rights to the source images cannot be verified; a dataset can change without a DOI-backed version |
| 11 photos from the earlier demo | Origin and licence unknown |

## 8. Model weights

The base weights (pretrained on COCO) are downloaded from Ultralytics
releases (`https://github.com/ultralytics/assets/releases/download/<release>/<name>.pt`)
into `data/models/` (not in git). The weights are licensed under AGPL-3.0
(Ultralytics), see `docs/en/CV.md`, section 5; models fine-tuned from them
inherit these terms. The checksums match the release files (verified by
downloading them).

| File | Release | Size, bytes | SHA-256 |
|---|---|---|---|
| `yolov5nu.pt` | `v8.3.0` | 5,562,759 | `9e9c1be448b0e1b8598975a9abcab9a0fd0e21182eb422cda7f044a0442d0937` |
| `yolov5su.pt` | `v8.3.0` | 18,581,255 | `054272ddbbb3035cea7ff6b97e5becea63d2cc57a4f06a2a8133f4d1a56e74ed` |
| `yolov5mu.pt` | `v8.3.0` | 50,589,507 | `02a430d1cec02dfabdcaf8afa05e3b967c19d3795a42c0ab8ad78bf2e24d016c` |
| `yolov8n.pt` | `v8.3.0` | 6,549,796 | `f59b3d833e2ff32e194b5bb8e08d211dc7c5bdf144b90d2c8412c47ccfc83b36` |
| `yolov8s.pt` | `v8.3.0` | 22,588,772 | `1f47a78bf100391c2a140b7ac73a1caae18c32779be7d310658112f7ac9aa78a` |
| `yolov8m.pt` | `v8.3.0` | 52,136,884 | `5d4a90cdc7a21786cc59cd19778e9eafff836df9e2da32524737c7ee6efe4fe5` |
| `yolov10n.pt` | `v8.3.0` | 5,860,383 | `11287ed0735678e7ba1ac2a9b3098c049155b3fde123992e724c1264bcc16b6f` |
| `yolov10s.pt` | `v8.3.0` | 16,623,111 | `65fa8332c38a7189597a268897bce6c1026f9499711b9761fb0c2c639b91d4d6` |
| `yolov10m.pt` | `v8.3.0` | 33,643,667 | `6dc78f7a88591cec1e8716b8f5c7e3aefa9206684f025d202be34439ccb329a0` |
| `yolo11n.pt` | `v8.3.0` | 5,613,764 | `0ebbc80d4a7680d14987a577cd21342b65ecfd94632bd9a8da63ae6417644ee1` |
| `yolo11s.pt` | `v8.3.0` | 19,313,732 | `85a76fe86dd8afe384648546b56a7a78580c7cb7b404fc595f97969322d502d5` |
| `yolo11m.pt` | `v8.3.0` | 40,684,120 | `d5ffc1a674953a08e11a8d21e022781b1b23a19b730afc309290bd9fb5305b95` |
| `yolo26n.pt` | `v8.4.0` | 5,544,453 | `9b09cc8bf347f0fc8a5f7657480587f25db09b34bf33b0652110fb03a8ad4fef` |
| `yolo26s.pt` | `v8.4.0` | 20,422,725 | `646f8bc3fe0a656803d95c294f7852321748cb29d13466a1af8862e2db384a1b` |
| `yolo26m.pt` | `v8.4.0` | 44,255,705 | `401cea9ab23ad19246ff7744859816bc599f350e93c9dd30367b6f0a0745d0b7` |

The checksums of the exported ONNX files and fine-tuned weights are written
to `export.json` and `train.json` next to each model and to the
`manifest.json` of every evaluation.
