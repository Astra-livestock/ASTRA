"""
Counting pipeline — подсчёт прохода животных через линию/зону.

Архитектура:
    1. Кадр (RGB) → детекция (выдает bbox-ы + score).
    2. Tracker связывает bbox-ы между кадрами в треки.
    3. Каждый трек пересекает линию пересечения или полигон.
    4. По направлению движения определяется in/out.

Реализация:
    - Базовый детектор — порог по среднему цвету (заглушка для baseline);
      для production — подключение YOLO/RF-DETR/RT-DETR через ModelVersion.
    - Tracker — IoU-tracker (без deep features); достаточно для скота при
      низкой FPS (≤15) и большом разрешении.
    - Зона задаётся в zone_config:
        {"line": [[x1,y1],[x2,y2]]}                                  — линия
        {"polygon": [[x1,y1], [x2,y2], ...]}                         — полигон
        {"gate": {"line_a": [...], "line_b": [...]}}                 — двойная
                                                                       линия
                                                                       gate-pair
                                                                       (вошёл
                                                                       только
                                                                       если
                                                                       пересёк
                                                                       обе)
    - Защита от двойного счёта:
        * `min_track_length` — трек должен прожить ≥ N кадров до зачёта.
        * `cooldown_frames`  — «тишина» после засчитанного пересечения, в
                                течение которой тот же track_id игнорируется.
        * Эффективное окно подавления для polygon (debounce/hysteresis) =
          `cooldown_frames + min_track_length`: после события сначала
          cooldown_frames кадров «глухоты», затем min_track_length кадров
          стабильности в новом состоянии — только потом можно засчитать
          обратный переход. Это убирает двойной счёт при дрожании трека
          на границе зоны.

Все алгоритмы написаны на NumPy + Pillow. Зависимости от opencv/torch
импортируются ЛЕНИВО — отсутствие модели не должно ломать импорт пайплайна.

Все пороги имеют fallback на Django settings (CV_DEFAULT_*), что позволяет
менять поведение через .env без правки кода.
"""
from __future__ import annotations

import dataclasses
import logging
from datetime import UTC, datetime

logger = logging.getLogger(__name__)


def _settings_default(name: str, fallback):
    """Безопасно вернуть Django setting; вернуть fallback если settings ещё нет."""
    try:
        from django.conf import settings  # local import: модуль работает и без django
        return getattr(settings, name, fallback)
    except Exception:
        return fallback


@dataclasses.dataclass
class Detection:
    """Один найденный объект (потенциально животное) на кадре."""

    bbox: tuple[int, int, int, int]  # (x1, y1, x2, y2)
    score: float
    class_id: int = 0
    class_name: str = "animal"


@dataclasses.dataclass
class TrackState:
    """Состояние одного трека (одно животное в кадре)."""

    track_id: str
    bbox: tuple[int, int, int, int]
    score: float
    last_seen_frame: int
    crossed_in: bool = False
    crossed_out: bool = False
    centroid_history: list[tuple[float, float]] = dataclasses.field(default_factory=list)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _iou(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1 = max(ax1, bx1)
    iy1 = max(ay1, by1)
    ix2 = min(ax2, bx2)
    iy2 = min(ay2, by2)
    iw = max(0, ix2 - ix1)
    ih = max(0, iy2 - iy1)
    inter = iw * ih
    area_a = max(0, ax2 - ax1) * max(0, ay2 - ay1)
    area_b = max(0, bx2 - bx1) * max(0, by2 - by1)
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


def _centroid(bbox: tuple[int, int, int, int]) -> tuple[float, float]:
    x1, y1, x2, y2 = bbox
    return ((x1 + x2) / 2.0, (y1 + y2) / 2.0)


def _side_of_line(point: tuple[float, float], line: tuple[tuple[float, float], tuple[float, float]]) -> int:
    """Возвращает 1, -1, 0 в зависимости от стороны точки относительно линии.

    Использует знак векторного произведения (нормаль линии).
    """
    (x1, y1), (x2, y2) = line
    px, py = point
    cross = (x2 - x1) * (py - y1) - (y2 - y1) * (px - x1)
    if cross > 1e-6:
        return 1
    if cross < -1e-6:
        return -1
    return 0


# ---------------------------------------------------------------------------
# Detector (heuristic baseline)
# ---------------------------------------------------------------------------
class HeuristicDetector:
    """
    Эвристический детектор — отделяет тёмные ИЛИ контрастные пятна от фона.

    Используется как baseline для теста pipeline БЕЗ обученных моделей.
    В production — заменяется на DETRDetector / YoloDetector (см. ниже).

    Режимы:
        mode="dark"    : ищем тёмные пятна (default — для реальных фото на свету).
        mode="bright"  : ищем светлые пятна (для тёмного фона / ночной съёмки).
        mode="contrast": ищем любые пятна, отличающиеся от фона больше чем N*std
                         (универсальный, чуть тяжелее по CPU).
    """

    NAME = "heuristic_motion_blob"

    def __init__(
        self,
        min_area_frac: float = 0.005,
        max_area_frac: float = 0.5,
        mode: str = "contrast",
        std_threshold: float = 0.7,
    ):
        self.min_area_frac = min_area_frac
        self.max_area_frac = max_area_frac
        self.mode = mode
        self.std_threshold = std_threshold

    def detect(self, rgb) -> list[Detection]:

        if rgb is None:
            return []
        if rgb.ndim != 3:
            return []
        h, w, _ = rgb.shape
        total_area = h * w
        gray = rgb.mean(axis=2)
        mean = float(gray.mean())
        std = float(gray.std())
        if self.mode == "bright":
            thr = min(220.0, mean + std * self.std_threshold)
            mask = (gray > thr).astype("uint8")
        elif self.mode == "contrast":
            # |gray - mean| > std * k → пятно (любого знака).
            delta = (gray - mean).__abs__()
            mask = (delta > std * self.std_threshold).astype("uint8")
        else:  # "dark" (исторический дефолт)
            thr = max(60.0, mean - std * self.std_threshold)
            mask = (gray < thr).astype("uint8")

        # Простая компонента связности через flood fill (numpy).
        try:
            from scipy.ndimage import label
            labels, n = label(mask)
        except Exception:
            return []

        detections: list[Detection] = []
        for lab in range(1, n + 1):
            ys, xs = (labels == lab).nonzero()  # метка из label() всегда непуста
            area = xs.size
            if area / total_area < self.min_area_frac:
                continue
            if area / total_area > self.max_area_frac:
                continue
            x1, y1, x2, y2 = int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())
            # Эвристика не оценивает вероятность. Раньше score = доля площади × 4,
            # и животное обычного размера (3–5 % кадра) получало 0,12–0,2 — ниже
            # порога CV_DEFAULT_CONFIDENCE (0,25): подсчёт без модели всегда был нулевым.
            # Теперь 0,5…0,95 — проходит порог по умолчанию и растёт с размером пятна.
            score = round(min(0.95, 0.5 + area / total_area), 3)
            detections.append(Detection(bbox=(x1, y1, x2, y2), score=score, class_id=0, class_name="sheep"))
        return detections


class ModelBackedDetector:
    """
    Адаптер к обученной модели (RF-DETR / RT-DETR / YOLO).

    Веса передаются через ModelVersion.weights_path. Поддерживаются ONNX
    (через onnxruntime) и TorchScript (.pt) — через torch. Реальные веса
    подключаются администратором; БЕЗ весов используется HeuristicDetector.
    """

    def __init__(self, model_version):
        from .registry import build_inference_backend

        self.model_version = model_version
        self.backend = build_inference_backend(model_version)

    def detect(self, rgb) -> list[Detection]:
        if self.backend is None:
            return []
        return self.backend.detect(rgb)


def get_detector(model_version=None, candidate_score: float | None = None):
    """
    Детектор для подсчёта. candidate_score — порог, до которого модель отдаёт
    рамки (ниже рабочего порога подсчёта): по числу слабых кандидатов
    CountingPipeline оценивает риск недосчёта. NMS идёт от сильных рамок к
    слабым, поэтому набор рамок выше рабочего порога от этого не меняется.
    """
    if model_version is None or model_version.is_baseline or not model_version.weights_path:
        return HeuristicDetector()
    if candidate_score is not None:
        import copy

        config = dict(model_version.config_json or {})
        current = float(config.get("score_threshold") or _settings_default("CV_DEFAULT_CONFIDENCE", 0.25))
        config["score_threshold"] = min(current, float(candidate_score))
        model_version = copy.copy(model_version)
        model_version.config_json = config
    detector = ModelBackedDetector(model_version)
    if detector.backend is None:
        # Веса не загрузились (нет рантайма, файла или формат не тот): иначе
        # подсчёт молча дал бы ноль — считаем эвристикой и пишем в лог.
        logger.warning("Модель %s недоступна — подсчёт эвристическим детектором.", model_version.id)
        return HeuristicDetector()
    return detector


# ---------------------------------------------------------------------------
# IoU Tracker
# ---------------------------------------------------------------------------
class IoUTracker:
    """
    IoU-Tracker: связывает детекции между кадрами по перекрытию bbox.

    Очень простой, но достаточный при стабильной камере и животных,
    движущихся последовательно. Для high-occlusion случаев лучше DeepSORT
    (требует ML-фичей и не работает на CPU быстро).
    """

    def __init__(
        self,
        iou_threshold: float | None = None,
        max_missing_frames: int | None = None,
    ):
        self.iou_threshold = (
            iou_threshold if iou_threshold is not None
            else _settings_default("CV_DEFAULT_TRACKER_IOU", 0.3)
        )
        self.max_missing_frames = (
            max_missing_frames if max_missing_frames is not None
            else _settings_default("CV_DEFAULT_TRACKER_MAX_MISSING", 5)
        )
        self._next_id = 1
        self._tracks: dict[str, TrackState] = {}

    def update(self, detections: list[Detection], frame_index: int) -> list[TrackState]:
        """Обновить треки на основе детекций текущего кадра."""
        # 1. Greedy IoU-matching.
        unmatched_tracks = set(self._tracks.keys())
        matched_pairs: list[tuple[str, Detection]] = []

        for det in detections:
            best_track = None
            best_iou = self.iou_threshold
            for tid in list(unmatched_tracks):
                cur_iou = _iou(self._tracks[tid].bbox, det.bbox)
                if cur_iou > best_iou:
                    best_iou = cur_iou
                    best_track = tid
            if best_track is not None:
                unmatched_tracks.discard(best_track)
                matched_pairs.append((best_track, det))
            else:
                # Новый трек. Центр рамки добавляется ниже, в шаге 2, как и у
                # продолженных треков: длина истории равна числу наблюдений, и
                # min_track_length в ZoneEvaluator считает именно наблюдения.
                new_id = f"trk-{self._next_id}"
                self._next_id += 1
                self._tracks[new_id] = TrackState(
                    track_id=new_id,
                    bbox=det.bbox,
                    score=det.score,
                    last_seen_frame=frame_index,
                )
                matched_pairs.append((new_id, det))

        # 2. Обновить bbox и историю для matched.
        for tid, det in matched_pairs:
            t = self._tracks[tid]
            t.bbox = det.bbox
            t.score = det.score
            t.last_seen_frame = frame_index
            t.centroid_history.append(_centroid(det.bbox))
            if len(t.centroid_history) > 30:
                t.centroid_history = t.centroid_history[-30:]

        # 3. Удалить треки, которые давно не видим.
        for tid in list(self._tracks.keys()):
            if frame_index - self._tracks[tid].last_seen_frame > self.max_missing_frames:
                del self._tracks[tid]

        return list(self._tracks.values())

    @property
    def active_tracks(self) -> list[TrackState]:
        return list(self._tracks.values())


# ---------------------------------------------------------------------------
# Counting pipeline
# ---------------------------------------------------------------------------
@dataclasses.dataclass
class CrossingEvent:
    track_id: str
    direction: str  # "in" | "out" | "rejected"
    score: float
    bbox: tuple[int, int, int, int]
    occurred_at: str


# ---------------------------------------------------------------------------
# Zone evaluator — линия / полигон / gate (две линии, чтобы подтверждать)
# ---------------------------------------------------------------------------
def _point_in_polygon(point: tuple[float, float], polygon: list[tuple[float, float]]) -> bool:
    """Ray casting: точка внутри полигона ↔ нечётное число пересечений с лучом."""
    x, y = point
    n = len(polygon)
    if n < 3:
        return False
    inside = False
    j = n - 1
    for i in range(n):
        xi, yi = polygon[i]
        xj, yj = polygon[j]
        intersects = ((yi > y) != (yj > y)) and (
            x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-9) + xi
        )
        if intersects:
            inside = not inside
        j = i
    return inside


@dataclasses.dataclass
class _ZoneState:
    """Что известно о треке в контексте зоны."""
    last_side: int = 0          # для линии: -1 / 0 / +1
    last_inside: bool = False   # для полигона: внутри / снаружи
    last_count_frame: int = -10_000  # frame_index последнего засчитанного перехода


class ZoneEvaluator:
    """
    Универсальный определитель «трек пересёк зону»:

    - kind == "line"     → пересечение прямой (как раньше)
    - kind == "polygon"  → вход внутрь / выход наружу полигона
    - kind == "gate"     → пара линий A→B (in: A потом B), B→A (out: B потом A) —
                          уменьшает ложные срабатывания на гулянии животного у одной линии.

    Параметры robustness:
    - min_track_length: трек короче ⇒ событие не засчитывается;
    - cooldown_frames: повторное пересечение того же track_id раньше — игнорируется;
    - direction_mode: какой знак считать «in» (into_pen / out_of_pen).
    """

    KIND_LINE = "line"
    KIND_POLYGON = "polygon"
    KIND_GATE = "gate"

    def __init__(
        self,
        zone_config: dict | None,
        direction_mode: str = "into_pen",
        min_track_length: int | None = None,
        cooldown_frames: int | None = None,
    ):
        cfg = zone_config or {}
        self.direction_mode = direction_mode
        self.min_track_length = (
            min_track_length if min_track_length is not None
            else _settings_default("CV_DEFAULT_MIN_TRACK_LENGTH", 3)
        )
        self.cooldown_frames = (
            cooldown_frames if cooldown_frames is not None
            else _settings_default("CV_DEFAULT_CROSS_COOLDOWN_FRAMES", 15)
        )

        self.kind: str | None = None
        self.line: tuple[tuple[float, float], tuple[float, float]] | None = None
        self.line_b: tuple[tuple[float, float], tuple[float, float]] | None = None
        self.polygon: list[tuple[float, float]] | None = None

        if "gate" in cfg and isinstance(cfg["gate"], dict):
            gate = cfg["gate"]
            la = gate.get("line_a")
            lb = gate.get("line_b")
            if la and lb and len(la) == 2 and len(lb) == 2:
                self.kind = self.KIND_GATE
                self.line = ((float(la[0][0]), float(la[0][1])), (float(la[1][0]), float(la[1][1])))
                self.line_b = ((float(lb[0][0]), float(lb[0][1])), (float(lb[1][0]), float(lb[1][1])))
        elif "polygon" in cfg and isinstance(cfg["polygon"], list) and len(cfg["polygon"]) >= 3:
            self.kind = self.KIND_POLYGON
            self.polygon = [(float(p[0]), float(p[1])) for p in cfg["polygon"]]
        elif "line" in cfg and isinstance(cfg["line"], list) and len(cfg["line"]) == 2:
            self.kind = self.KIND_LINE
            p1, p2 = cfg["line"]
            self.line = ((float(p1[0]), float(p1[1])), (float(p2[0]), float(p2[1])))

        # per-track state
        self._states: dict[str, _ZoneState] = {}
        # для gate — отдельный последний side по line_b
        self._gate_b_side: dict[str, int] = {}

    @property
    def configured(self) -> bool:
        return self.kind is not None

    def step(self, track, frame_index: int) -> str | None:
        """
        Обработать один трек на одном кадре. Возвращает 'in'/'out' если в этом
        кадре зачтено пересечение, иначе None.

        track: TrackState (есть .track_id, .bbox, .centroid_history)
        """
        if not self.configured:
            return None

        track_age = len(track.centroid_history)
        cen = _centroid(track.bbox)
        st = self._states.setdefault(track.track_id, _ZoneState())

        # Окно подавления: cooldown_frames «глухоты» + min_track_length
        # кадров стабильности в новом состоянии (debounce/hysteresis).
        # Это убирает двойной счёт при дрожании трека на границе зоны.
        in_cooldown = (frame_index - st.last_count_frame) <= (
            self.cooldown_frames + self.min_track_length
        )

        result: str | None = None

        if self.kind == self.KIND_POLYGON:
            inside = _point_in_polygon(cen, self.polygon or [])
            if (
                not in_cooldown
                and track_age >= self.min_track_length
                and st.last_inside != inside
                and st.last_inside is not None
            ):
                # Вход внутрь = "in" (into_pen семантика); наружу = "out".
                direction = "in" if inside else "out"
                if self.direction_mode == "out_of_pen":
                    direction = "out" if inside else "in"
                result = direction
                st.last_count_frame = frame_index
            # last_inside обновляем ТОЛЬКО вне окна подавления: иначе
            # переход «съедается» во время cooldown/stability и обратный
            # переход не будет засчитан.
            if not in_cooldown:
                st.last_inside = inside

        elif self.kind == self.KIND_LINE:
            side = _side_of_line(cen, self.line)  # type: ignore[arg-type]
            if (
                not in_cooldown
                and track_age >= self.min_track_length
                and side != 0
                and st.last_side != 0
                and side != st.last_side
            ):
                if side > 0:
                    direction = "in" if self.direction_mode == "into_pen" else "out"
                else:
                    direction = "out" if self.direction_mode == "into_pen" else "in"
                result = direction
                st.last_count_frame = frame_index
            if side != 0:
                st.last_side = side

        elif self.kind == self.KIND_GATE:
            # Gate: чтобы засчитать "in", трек должен сначала пересечь A, потом B.
            # Реализация: считаем кросс A — запоминаем направление; на кроссе B
            # подтверждаем, если оно совпадает.
            side_a = _side_of_line(cen, self.line)  # type: ignore[arg-type]
            side_b = _side_of_line(cen, self.line_b)  # type: ignore[arg-type]
            crossed_a = (
                side_a != 0 and st.last_side != 0 and side_a != st.last_side
            )
            crossed_b = (
                side_b != 0
                and self._gate_b_side.get(track.track_id, 0) != 0
                and side_b != self._gate_b_side.get(track.track_id, 0)
            )
            if (
                not in_cooldown
                and track_age >= self.min_track_length
                and (crossed_a or crossed_b)
            ):
                # Условный приоритет: «вошёл в загон» = пересёк A в положительную
                # сторону, потом B. Здесь упрощённо — любое пересечение в любую
                # сторону одной линии маркирует pending; пересечение второй —
                # подтверждает. Переусложнять без реального кейса фермы не стоит.
                if crossed_a:
                    self._gate_b_side[track.track_id] = side_b  # запомнить чтобы B-cross увидел переход
                if crossed_b:
                    direction = "in" if side_b > 0 else "out"
                    if self.direction_mode == "out_of_pen":
                        direction = "out" if side_b > 0 else "in"
                    result = direction
                    st.last_count_frame = frame_index
            if side_a != 0:
                st.last_side = side_a
            if side_b != 0:
                self._gate_b_side[track.track_id] = side_b

        return result


class CountingPipeline:
    """
    Состояние, кадр-за-кадром обновляет треки и фиксирует пересечения линии/полигона.

    Использование:
        pipeline = CountingPipeline(
            detector=...,
            zone_config={"line": [[x1,y1],[x2,y2]]} | {"polygon": [...]},
        )
        for frame_idx, frame_rgb in enumerate(stream):
            events = pipeline.step(frame_rgb, frame_idx)
            for ev in events:
                ... сохранить CountingEvent ...

    Для обратной совместимости конструктор принимает старый аргумент `line`.
    """

    def __init__(
        self,
        detector,
        line: tuple[tuple[float, float], tuple[float, float]] | None = None,
        direction_mode: str = "into_pen",
        min_score: float | None = None,
        zone_config: dict | None = None,
        min_track_length: int | None = None,
        cooldown_frames: int | None = None,
        difficult_callback=None,
        keep_classes: list | tuple | None = None,
        candidate_score: float | None = None,
    ):
        self.detector = detector
        self.direction_mode = direction_mode
        # Какие классы детектора считать животными: id (int) или имена (str).
        # Пусто — все классы (модель, обученная на одном классе «sheep»).
        self.keep_classes = list(keep_classes or [])
        self._keep_ids = {int(c) for c in self.keep_classes if isinstance(c, int) or str(c).isdigit()}
        self._keep_names = {str(c).lower() for c in self.keep_classes if not str(c).isdigit()}
        self.min_score = (
            min_score if min_score is not None
            else _settings_default("CV_DEFAULT_CONFIDENCE", 0.25)
        )
        # Zone: если передан zone_config — используем его; иначе конструируем из line.
        if zone_config is None and line is not None:
            zone_config = {"line": [list(line[0]), list(line[1])]}
        self.zone = ZoneEvaluator(
            zone_config,
            direction_mode=direction_mode,
            min_track_length=min_track_length,
            cooldown_frames=cooldown_frames,
        )
        # для обратной совместимости — публикуем .line
        self.line = self.zone.line if self.zone.kind == ZoneEvaluator.KIND_LINE else None
        self.tracker = IoUTracker()
        self._count_in = 0
        self._count_out = 0
        self._confidence_sum = 0.0
        self._confidence_n = 0
        self._difficult_callback = difficult_callback
        # Слабые кандидаты (candidate_score ≤ score < min_score) не считаются,
        # но их доля — признак возможного недосчёта (docs/CV.md, раздел 3.2).
        self.candidate_score = (
            candidate_score if candidate_score is not None
            else _settings_default("CV_CANDIDATE_SCORE", 0.05)
        )
        self._n_counted_candidates = 0
        self._n_weak_candidates = 0

    def _class_allowed(self, det: Detection) -> bool:
        if not self.keep_classes:
            return True
        return det.class_id in self._keep_ids or str(det.class_name).lower() in self._keep_names

    def params_snapshot(self) -> dict:
        """Параметры, с которыми получен результат: сохраняются в сессии подсчёта."""
        zone = self.zone
        zone_desc: dict = {"kind": zone.kind}
        if zone.line is not None:
            zone_desc["line"] = [list(zone.line[0]), list(zone.line[1])]
        if zone.line_b is not None:
            zone_desc["line_b"] = [list(zone.line_b[0]), list(zone.line_b[1])]
        if zone.polygon is not None:
            zone_desc["polygon"] = [list(p) for p in zone.polygon]
        return {
            "detector": "heuristic" if isinstance(self.detector, HeuristicDetector) else "model",
            "min_score": self.min_score,
            "keep_classes": list(self.keep_classes),
            "direction_mode": self.direction_mode,
            "tracker": {
                "kind": "iou_greedy",
                "iou_threshold": self.tracker.iou_threshold,
                "max_missing_frames": self.tracker.max_missing_frames,
            },
            "zone": zone_desc,
            "min_track_length": zone.min_track_length,
            "cooldown_frames": zone.cooldown_frames,
            "candidates": self.candidate_stats(),
        }

    def candidate_stats(self) -> dict:
        """Сколько рамок прошло рабочий порог и сколько осталось ниже него за всю сессию."""
        total = self._n_counted_candidates + self._n_weak_candidates
        return {
            "candidate_score": self.candidate_score,
            "counted": self._n_counted_candidates,
            "weak": self._n_weak_candidates,
            "weak_share": round(self._n_weak_candidates / total, 4) if total else None,
        }

    def step(self, frame_rgb, frame_index: int, detections: list[Detection] | None = None) -> list[CrossingEvent]:
        """Один кадр. detections — уже полученные детекции этого кадра (чтобы не вызывать детектор повторно)."""
        dets_all = detections if detections is not None else self.detector.detect(frame_rgb)
        dets_all = [d for d in dets_all if self._class_allowed(d)]
        dets = [d for d in dets_all if d.score >= self.min_score]
        self._n_counted_candidates += len(dets)
        self._n_weak_candidates += sum(1 for d in dets_all if self.candidate_score <= d.score < self.min_score)
        # Сообщить о «спорном» кадре, если есть детекции — но все слабые (<0.5).
        if (
            self._difficult_callback is not None
            and dets_all
            and not dets
        ):
            try:
                self._difficult_callback(
                    frame_index=frame_index,
                    rgb=frame_rgb,
                    reason="all_low_confidence",
                    detections=dets_all,
                )
            except Exception as exc:  # callback не должен валить пайплайн
                logger.warning("difficult_callback failed: %s", exc)
        tracks = self.tracker.update(dets, frame_index)
        events: list[CrossingEvent] = []

        if not self.zone.configured:
            return events

        for trk in tracks:
            direction = self.zone.step(trk, frame_index)
            if direction is None:
                continue
            if direction == "in":
                self._count_in += 1
            else:
                self._count_out += 1
            self._confidence_sum += float(trk.score)
            self._confidence_n += 1
            events.append(
                CrossingEvent(
                    track_id=trk.track_id,
                    direction=direction,
                    score=float(trk.score),
                    bbox=trk.bbox,
                    occurred_at=datetime.now(UTC).isoformat(),
                )
            )

        return events

    @property
    def raw_count_in(self) -> int:
        return self._count_in

    @property
    def raw_count_out(self) -> int:
        return self._count_out

    @property
    def average_confidence(self) -> float:
        return self._confidence_sum / self._confidence_n if self._confidence_n else 0.0
