"""Демо-запуск полного цикла: источник → модель → статусы мест.

Запуск из папки ``ml/``::

    python -m parkview_ml.run --source data/yard.mp4 --zones zones/yard.json --show
    python -m parkview_ml.run --source rtsp://... --zones zones/cam-1.json --interval 2

Каждый обработанный кадр печатается в stdout одной строкой JSON
(формат — :meth:`OccupancyResult.to_dict`). Бэкенд может делать то же самое
у себя в воркере, вместо печати сохраняя результат в БД.
"""

from __future__ import annotations

import argparse
import json
import time

import cv2

from .inference import DEFAULT_BOTTOM_FRACTION, DEFAULT_THRESHOLD, detect_occupancy
from .model import load_model
from .smoothing import StatusSmoother
from .stream import iter_frames
from .visualize import draw_result
from .zones import load_zones


def main() -> None:
    parser = argparse.ArgumentParser(description="ParkView: занятость парковочных мест по видео")
    parser.add_argument("--source", required=True, help="RTSP/HTTP URL, путь к видео или номер веб-камеры")
    parser.add_argument("--zones", required=True, help="JSON с разметкой мест")
    parser.add_argument("--interval", type=float, default=2.0, help="Секунд между обрабатываемыми кадрами")
    parser.add_argument("--weights", default=None, help="Веса .onnx или .pt (по умолчанию weights/yolo11n.onnx, если есть)")
    parser.add_argument("--device", default="cpu", help="cpu / cuda / mps")
    parser.add_argument("--imgsz", type=int, default=640, help="Размер входа сети")
    parser.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD, help="Порог перекрытия места")
    parser.add_argument("--bottom", type=float, default=DEFAULT_BOTTOM_FRACTION, help="Доля бокса снизу")
    parser.add_argument("--smooth", type=int, default=3, help="Сколько кадров подряд нужно для смены статуса")
    parser.add_argument("--show", action="store_true", help="Показать окно с разметкой (q — выход)")
    args = parser.parse_args()

    zones = load_zones(args.zones)
    detector = load_model(args.weights, device=args.device, imgsz=args.imgsz)
    smoother = StatusSmoother(args.smooth)

    for frame in iter_frames(args.source, args.interval):
        started = time.perf_counter()
        raw = detect_occupancy(detector, frame, zones, args.threshold, args.bottom)
        result = smoother.update(raw)
        payload = result.to_dict()
        payload["inference_ms"] = round((time.perf_counter() - started) * 1000, 1)
        print(json.dumps(payload, ensure_ascii=False), flush=True)

        if args.show and frame is not None:
            cv2.imshow("ParkView", draw_result(frame, zones, result))
            if cv2.waitKey(1) & 0xFF == ord("q"):
                break
    cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
