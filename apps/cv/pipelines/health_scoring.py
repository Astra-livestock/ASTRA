"""
Health scoring pipeline — оценка состояния животного (BCS 1-5).

ВАЖНО:
    Это НЕ медицинский диагноз. Шкала 1-5 описывает видимое состояние
    упитанности и общую кондицию (Body Condition Score / Visual BCS).

Архитектура:
    1. baseline_heuristic — эвристика по тёмному пятну и его пропорциям
       (используется по умолчанию, не выдаётся за обученную модель).
    2. ModelBackedScorer — если зарегистрирована ModelVersion с
       task='health_scoring' и доступными весами, используется она.

Выход:
    - score: 1..5 целое.
    - confidence: float [0..1] (для baseline — низкая).
    - explanation: текст на русском.
    - evidence: список признаков (feature_code → value).
"""
from __future__ import annotations

import dataclasses
import logging
from typing import Any

from django.utils.translation import gettext, gettext_lazy


@dataclasses.dataclass
class HealthScoreResult:
    score: int
    confidence: float
    explanation: str
    evidence: list[dict[str, Any]]
    source: str  # baseline_heuristic | model
    model_name: str = ""


# Видо-специфичные подсказки в объяснении (BCS-шкала зависит от вида).
SPECIES_BCS_GUIDE = {
    "sheep": {
        1: gettext_lazy("крайне худой: позвоночник и рёбра отчётливо видны"),
        2: gettext_lazy("худой: рёбра прощупываются, мускулатура слабая"),
        3: gettext_lazy("норма: округлая форма, рёбра прощупываются с лёгким нажимом"),
        4: gettext_lazy("выше нормы: рёбра прощупываются с трудом, заметные жировые отложения"),
        5: gettext_lazy("ожирение: рёбра не прощупываются, выраженные жировые подушки"),
    },
    "goat": {
        1: gettext_lazy("крайне худой: позвоночник и рёбра выступают, минимум мускулатуры"),
        2: gettext_lazy("худой: рёбра видны, бок втянут"),
        3: gettext_lazy("норма: ровный контур, рёбра прощупываются под кожей"),
        4: gettext_lazy("выше нормы: округлый бок, рёбра под жировой прослойкой"),
        5: gettext_lazy("ожирение: выраженные жировые отложения по спине и крестцу"),
    },
    "cattle_dairy": {
        1: gettext_lazy("крайне худая: позвонки и тазовые кости выступают, бок втянут"),
        2: gettext_lazy("худая: рёбра и тазовая область заметны"),
        3: gettext_lazy("норма: лёгкое углубление в области тазовой кости"),
        4: gettext_lazy("выше нормы: тазовая область сглажена, жировые отложения у хвоста"),
        5: gettext_lazy("ожирение: выраженные жировые подушки у хвоста и подгрудка"),
    },
    "cattle_beef": {
        1: gettext_lazy("крайне худой: позвоночник и рёбра выступают"),
        2: gettext_lazy("худой: бёдра впалые, рёбра прощупываются"),
        3: gettext_lazy("норма: ровный контур, бёдра округлые"),
        4: gettext_lazy("выше нормы: жировые отложения на крестце"),
        5: gettext_lazy("ожирение: выраженные подушки на крестце и подгрудке"),
    },
    "horse": {
        1: gettext_lazy("крайне худая: рёбра, позвоночник, бёдра выпуклые"),
        2: gettext_lazy("худая: рёбра видны без нажима"),
        3: gettext_lazy("норма: рёбра прощупываются с лёгким нажимом"),
        4: gettext_lazy("выше нормы: рёбра прощупываются с трудом, гребень шеи плотный"),
        5: gettext_lazy("ожирение: гребень шеи и подгрудок выраженные"),
    },
}


class BaselineHeuristicScorer:
    """
    Эвристика на тёмном силуэте: оценивает соотношение высоты/ширины
    и заполнения bbox.

    Это НЕ обученная модель. Используется только для smoke-тестов,
    демонстрации и резервного режима, когда обученной модели нет.
    """

    NAME = "baseline_heuristic_v1"

    def __init__(self, species_code: str = "unknown"):
        self.species_code = species_code

    def score(self, rgb=None, depth=None, points=None) -> HealthScoreResult:

        if rgb is None:
            return HealthScoreResult(
                score=3, confidence=0.1,
                explanation=gettext(
                    "Нет цветного снимка. Возвращена нейтральная оценка 3 (норма) — резервный "
                    "режим эвристики. Это не медицинский диагноз."
                ),
                evidence=[{"feature_code": "no_rgb", "value_text": "n/a"}],
                source="baseline_heuristic",
                model_name=self.NAME,
            )

        if rgb.ndim != 3:
            return HealthScoreResult(
                score=3, confidence=0.05,
                explanation=gettext("Неподдерживаемый формат изображения."),
                evidence=[],
                source="baseline_heuristic",
                model_name=self.NAME,
            )

        h, w, _ = rgb.shape
        gray = rgb.mean(axis=2)
        thr = max(50.0, float(gray.mean()) - float(gray.std()) * 0.7)
        mask = gray < thr
        if not mask.any():
            return HealthScoreResult(
                score=3, confidence=0.1,
                explanation=gettext("Силуэт животного не обнаружен на кадре."),
                evidence=[{"feature_code": "silhouette_missing", "value_text": "true"}],
                source="baseline_heuristic",
                model_name=self.NAME,
            )

        ys, xs = mask.nonzero()
        x1, y1, x2, y2 = int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())
        bbox_w = max(1, x2 - x1)
        bbox_h = max(1, y2 - y1)
        bbox_area = bbox_w * bbox_h
        fill = mask[y1: y2 + 1, x1: x2 + 1].sum() / bbox_area
        aspect = bbox_w / bbox_h

        # Эвристика: чем выше fill (бокс целиком заполнен животным), тем
        # вероятнее повышенная упитанность.
        # Чем шире aspect (W/H), тем животное короче и более «плотное».
        score_float = 3.0
        score_float += (fill - 0.55) * 4.0
        score_float += (aspect - 1.2) * 1.5
        score = int(round(max(1, min(5, score_float))))

        # confidence низкая — это эвристика.
        confidence = float(max(0.15, min(0.45, 0.5 - abs(fill - 0.6))))

        guide = SPECIES_BCS_GUIDE.get(self.species_code or "unknown", {})
        descriptor = guide.get(score, "")
        explanation = gettext(
            "Эвристическая оценка по форме силуэта (заполнение {fill}, соотношение сторон {aspect}). "
            "Описание для оценки {score} с учётом вида: {descriptor}. "
            "Это эвристика, а не обученная модель."
        ).format(fill=f"{fill:.2f}", aspect=f"{aspect:.2f}", score=score,
                 descriptor=descriptor or gettext("оценка упитанности по 5-балльной шкале"))

        evidence = [
            {"feature_code": "bbox_w", "feature_label": gettext("Ширина силуэта, пикс."), "value_numeric": float(bbox_w)},
            {"feature_code": "bbox_h", "feature_label": gettext("Высота силуэта, пикс."), "value_numeric": float(bbox_h)},
            {"feature_code": "fill_ratio", "feature_label": gettext("Заполнение рамки"), "value_numeric": float(fill)},
            {"feature_code": "aspect", "feature_label": gettext("Соотношение ширины и высоты"), "value_numeric": float(aspect)},
        ]

        return HealthScoreResult(
            score=score,
            confidence=confidence,
            explanation=explanation,
            evidence=evidence,
            source="baseline_heuristic",
            model_name=self.NAME,
        )


class ModelBackedScorer:
    """
    Адаптер к обученной модели health-scoring.

    Веса и backend подключаются через ModelVersion + apps.cv.pipelines.registry.
    Если backend не доступен — бросает RuntimeError; вызывающий код должен
    fallback'ить на BaselineHeuristicScorer.
    """

    def __init__(self, model_version, species_code: str = "unknown"):
        from .registry import build_health_scoring_backend

        self.model_version = model_version
        self.species_code = species_code
        self.backend = build_health_scoring_backend(model_version)

    def score(self, rgb=None, depth=None, points=None) -> HealthScoreResult:
        if self.backend is None:
            raise RuntimeError(
                gettext("Backend для модели health-scoring не загружен. "
                "Проверьте ModelVersion.weights_path и framework."),
            )
        result_dict = self.backend.score(rgb=rgb, depth=depth, points=points)
        return HealthScoreResult(
            score=int(result_dict["score"]),
            confidence=float(result_dict.get("confidence", 0.0)),
            explanation=str(result_dict.get("explanation", "")),
            evidence=list(result_dict.get("evidence", [])),
            source="model",
            model_name=f"{self.model_version.name}@{self.model_version.version}",
        )


def get_scorer(model_version=None, species_code: str = "unknown"):
    """Выбрать scorer: модель если есть, иначе baseline."""
    if model_version is not None and model_version.weights_path and not model_version.is_baseline:
        scorer = ModelBackedScorer(model_version, species_code=species_code)
        if scorer.backend is not None:
            return scorer
        # Деградируем до baseline, но логируем.
        logging.getLogger(__name__).warning(
            "Health-scoring model %s unavailable, falling back to baseline.", model_version.id,
        )
    return BaselineHeuristicScorer(species_code=species_code)
