#!/usr/bin/env python
"""
generate_sample_video.py — генерирует короткое демо-видео для VideoFileCameraAdapter.

Зачем: чтобы на демо/тесте не зависеть от наличия mp4-файла с фермы. Скрипт
рисует синтетическую сцену — два «барана» (тёмные прямоугольники) движутся
слева направо через рамку, плюс штамп времени и кадра. На glance похоже на
видео с реальной фермы и хорошо подходит для проверки счёта по линии.

Использование:
    python scripts/generate_sample_video.py
    python scripts/generate_sample_video.py --out media/cv_demo/sample.mp4 --seconds 12

Рядом с видео пишется эталон <out>.gt.json: линия подсчёта (zone_config),
каждое пересечение (животное, кадр, направление) и итог count_in/count_out.
Эталон вычисляется из тех же координат, по которым рисуются кадры, поэтому
он точен по построению и не зависит от детектора. Положительная сторона
линии — правая: проход слева направо при direction=into_pen — «вход».

Если cv2 (opencv-python-headless) не установлен — fallback на PNG-sequence в
out/<basename>/frame_xxx.png; VideoFileCameraAdapter с PNG не работает, но
файл существует.

Скрипт автономный (без Django).
"""
from __future__ import annotations

import argparse
import contextlib
import json
import math
import sys
from pathlib import Path

# Сценарии — определяют, как движется стадо и где линия/полигон зоны.
SCENARIOS = {
    "gate_entry": {
        "description": "Овцы заходят слева направо через вертикальную линию (вход в загон).",
        "direction": "lr",
        "wrap": True,
        "wave_amp": 0.05,
    },
    "gate_exit": {
        "description": "Овцы выходят справа налево через вертикальную линию.",
        "direction": "rl",
        "wrap": True,
        "wave_amp": 0.05,
    },
    "herd_dense": {
        "description": "Плотное стадо, частые перекрытия (стресс-тест трекера).",
        "direction": "lr",
        "wrap": True,
        "wave_amp": 0.12,
    },
    "corridor": {
        "description": "Узкий коридор: овцы по одному, ID-стабильность.",
        "direction": "lr",
        "wrap": True,
        "wave_amp": 0.02,
    },
    "pen_dwell": {
        "description": "Овцы внутри загона (нет пересечений — нулевой счёт).",
        "direction": "static",
        "wrap": False,
        "wave_amp": 0.08,
    },
}


def animal_boxes(w, h, t_sec, n_animals=3, scenario="gate_entry"):
    """Рамки животных на момент t_sec: [(x1, y1, x2, y2, видно_целиком), ...]."""
    sc = SCENARIOS.get(scenario, SCENARIOS["gate_entry"])
    direction = sc["direction"]
    wave_amp = sc["wave_amp"]
    period_sec = 6.0
    boxes = []
    for i in range(n_animals):
        phase = (i / n_animals) + (t_sec / period_sec)
        if direction == "lr":
            x_norm = (phase % 1.4) - 0.2
        elif direction == "rl":
            x_norm = 1.2 - (phase % 1.4)
        else:  # static — толкаемся внутри правой половины
            x_norm = 0.55 + 0.3 * math.sin(t_sec * 0.6 + i * 1.7)
        cx = int(x_norm * w)
        cy = int(h * (0.55 + wave_amp * math.sin(t_sec * 1.4 + i * 2)))
        bw, bh = max(30, w // 8), max(30, h // 5)
        x1, y1 = cx - bw // 2, cy - bh // 2
        x2, y2 = cx + bw // 2, cy + bh // 2
        visible = 0 <= x1 < w and 0 <= x2 < w and 0 <= y1 < h and 0 <= y2 < h
        boxes.append((x1, y1, x2, y2, visible))
    return boxes


def ground_truth(seconds, fps, w, h, n_animals=3, scenario="gate_entry"):
    """Эталон пересечений вертикальной линии x = w // 2.

    Пересечение засчитывается, когда центр рамки переходит через линию между
    соседними кадрами и животное видно целиком в обоих кадрах (перенос
    спрайта с края на край кадра — не проход).
    """
    line_x = w // 2
    total_frames = int(seconds * fps)
    prev = None
    crossings = []
    for f in range(total_frames):
        boxes = animal_boxes(w, h, f / float(fps), n_animals, scenario)
        if prev is not None:
            for i, (b0, b1) in enumerate(zip(prev, boxes, strict=False)):
                if not (b0[4] and b1[4]):
                    continue
                c0, c1 = (b0[0] + b0[2]) / 2.0, (b1[0] + b1[2]) / 2.0
                if c0 < line_x <= c1:
                    crossings.append({"animal": i, "frame": f, "direction": "in"})
                elif c1 < line_x <= c0:
                    crossings.append({"animal": i, "frame": f, "direction": "out"})
        prev = boxes
    if scenario == "pen_dwell":
        # В сцене загона линии нет (зона — полигон, животные из него не выходят).
        crossings = []
        zone = None
    else:
        zone = {"line": [[line_x, h], [line_x, 0]]}
    return {
        "scenario": scenario,
        "seconds": seconds, "fps": fps, "width": w, "height": h, "animals": n_animals,
        "frames": total_frames,
        "direction_mode": "into_pen",
        "zone_config": zone,
        "count_in": sum(1 for c in crossings if c["direction"] == "in"),
        "count_out": sum(1 for c in crossings if c["direction"] == "out"),
        "crossings": crossings,
    }


def _frame(rng, w, h, t_sec, frame_idx, n_animals=3, scenario="gate_entry"):
    """Сгенерировать один кадр (BGR uint8) с движущимися «баранами».

    Фон — светлая «земля» (sand-grey), бараны — тёмные силуэты. Такой контраст
    хорошо ловится дефолтным HeuristicDetector (mode='contrast').

    scenario: ключ из SCENARIOS — определяет движение и направление.
    """
    import numpy as np

    # Светло-бежевый фон (песок/дорога).
    bg = np.zeros((h, w, 3), dtype=np.uint8)
    bg[:, :, 0] = 195  # B
    bg[:, :, 1] = 205  # G
    bg[:, :, 2] = 215  # R
    for y in range(0, h, 80):
        bg[y:y + 4, :, :] = (170, 175, 180)

    # Зона: для pen_dwell — полигональный загон (правая половина); иначе вертикальная линия.
    if scenario == "pen_dwell":
        # Полупрозрачный полигон-загон.
        pen_x1, pen_y1 = w // 3, h // 6
        pen_x2, pen_y2 = w - 20, h - 20
        # Рамка полигона
        bg[pen_y1:pen_y1 + 3, pen_x1:pen_x2, :] = (40, 165, 255)
        bg[pen_y2 - 3: pen_y2, pen_x1:pen_x2, :] = (40, 165, 255)
        bg[pen_y1:pen_y2, pen_x1:pen_x1 + 3, :] = (40, 165, 255)
        bg[pen_y1:pen_y2, pen_x2 - 3: pen_x2, :] = (40, 165, 255)
    else:
        line_x = w // 2
        bg[:, line_x - 1: line_x + 1, :] = (40, 165, 255)

    # Анимация баранов.
    for x1, y1, x2, y2, visible in animal_boxes(w, h, t_sec, n_animals, scenario):
        bw, bh = x2 - x1, y2 - y1
        body = (45, 55, 60)
        head = (35, 40, 45)
        legs = (20, 25, 30)
        if visible:
            bg[y1:y2, x1:x2] = body
            hx1 = min(w - 1, x2)
            hx2 = min(w - 1, x2 + bw // 3)
            hy1 = y1 + bh // 4
            hy2 = y1 + 3 * bh // 4
            if hx1 < hx2 and hy1 < hy2:
                bg[hy1:hy2, hx1:hx2] = head
            leg_h = bh // 3
            bg[y2:min(h, y2 + leg_h), x1:x1 + bw // 6] = legs
            bg[y2:min(h, y2 + leg_h), x2 - bw // 6: x2] = legs

    noise = rng.integers(-6, 6, size=(h, w, 3), dtype=np.int16)
    bg = np.clip(bg.astype(np.int16) + noise, 0, 255).astype("uint8")

    # Штамп в шапке.
    with contextlib.suppress(Exception):
        import cv2

        label = f"DEMO [{scenario}]  frame={frame_idx}  t={t_sec:5.2f}s  n={n_animals}"
        cv2.rectangle(bg, (0, 0), (w, 24), (0, 0, 0), thickness=-1)
        cv2.putText(bg, label, (8, 17),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
    return bg


def _write_video(out_path: Path, frames_iter, fps: int, size):
    import cv2

    out_path.parent.mkdir(parents=True, exist_ok=True)
    w, h = size
    for fourcc_str in ("mp4v", "avc1", "MJPG"):
        writer = cv2.VideoWriter(str(out_path), cv2.VideoWriter.fourcc(*fourcc_str), fps, (w, h))
        if writer.isOpened():
            used = fourcc_str
            break
        writer.release()
    else:
        raise RuntimeError("Ни один из кодеков (mp4v/avc1/MJPG) недоступен в cv2.")
    try:
        n = 0
        for f in frames_iter:
            writer.write(f)
            n += 1
        return n, used
    finally:
        writer.release()


def _write_png_seq(out_dir: Path, frames_iter):
    out_dir.mkdir(parents=True, exist_ok=True)
    n = 0
    for i, f in enumerate(frames_iter):
        try:
            from PIL import Image
            Image.fromarray(f[:, :, ::-1]).save(str(out_dir / f"frame_{i:06d}.png"))
        except Exception:
            break
        n += 1
    return n


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Сгенерировать демо-видео для VideoFileCameraAdapter.")
    p.add_argument("--out", default="media/cv_demo/sample.mp4", help="Куда сохранить mp4.")
    p.add_argument("--seconds", type=float, default=10.0, help="Длительность, сек.")
    p.add_argument("--fps", type=int, default=15, help="FPS.")
    p.add_argument("--width", type=int, default=960, help="Ширина кадра.")
    p.add_argument("--height", type=int, default=540, help="Высота кадра.")
    p.add_argument("--animals", type=int, default=3, help="Кол-во движущихся «баранов».")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--no-gt", action="store_true", help="Не писать эталон <out>.gt.json.")
    p.add_argument(
        "--scenario", default="gate_entry", choices=sorted(SCENARIOS.keys()),
        help="Сценарий движения: gate_entry/gate_exit/herd_dense/corridor/pen_dwell.",
    )
    args = p.parse_args(argv)

    try:
        import numpy as np
    except ImportError:
        print("numpy не установлен — генерация невозможна.", file=sys.stderr)
        return 2

    rng = np.random.default_rng(args.seed)
    total_frames = int(args.seconds * args.fps)
    size = (args.width, args.height)

    def _frames():
        for i in range(total_frames):
            t = i / float(args.fps)
            yield _frame(
                rng, args.width, args.height, t, i,
                n_animals=args.animals, scenario=args.scenario,
            )

    out = Path(args.out).expanduser()
    if not args.no_gt:
        gt = ground_truth(args.seconds, args.fps, args.width, args.height, args.animals, args.scenario)
        gt_path = out.with_name(out.name + ".gt.json")
        gt_path.parent.mkdir(parents=True, exist_ok=True)
        gt_path.write_text(json.dumps(gt, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"OK: эталон {gt_path}: in={gt['count_in']} out={gt['count_out']}")
    try:
        n, used = _write_video(out, _frames(), args.fps, size)
        print(f"OK: записано {n} кадров в {out} (кодек {used}, {args.width}x{args.height}@{args.fps})")
        return 0
    except Exception as exc:
        print(f"WARN: cv2 запись MP4 не удалась ({exc}). Fallback на PNG-sequence.", file=sys.stderr)
        png_dir = out.with_suffix("")
        n = _write_png_seq(png_dir, _frames())
        if n == 0:
            print("FAIL: ни cv2, ни Pillow не доступны.", file=sys.stderr)
            return 3
        print(f"OK (fallback): записано {n} PNG-кадров в {png_dir}/")
        return 0


if __name__ == "__main__":
    sys.exit(main())
