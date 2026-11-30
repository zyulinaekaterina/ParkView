"""Отрисовка результата поверх кадра — только для отладки и демо.

На сайт картинка не уходит (видео не передаётся и не хранится).
"""

from __future__ import annotations

import cv2
import numpy as np

from .inference import FREE, OCCUPIED, OccupancyResult
from .zones import CameraZones

# Цвета в BGR.
COLORS = {FREE: (80, 200, 80), OCCUPIED: (60, 60, 230)}
UNCOVERED_COLOR = (150, 150, 150)
DETECTION_COLOR = (0, 200, 255)


def draw_result(frame: np.ndarray, zones: CameraZones, result: OccupancyResult, alpha: float = 0.35) -> np.ndarray:
    """Нарисовать полигоны мест (зелёный — свободно, красный — занято) и боксы машин.

    Returns:
        Новое изображение; исходный ``frame`` не меняется.
    """
    height, width = frame.shape[:2]
    zones = zones.scaled_to(width, height)
    canvas = frame.copy()
    overlay = frame.copy()
    for spot in zones.spots:
        spot_result = result.spots.get(spot.spot_id)
        color = COLORS.get(spot_result.status, UNCOVERED_COLOR) if spot_result else UNCOVERED_COLOR
        pts = spot.polygon.astype(np.int32)
        cv2.fillPoly(overlay, [pts], color)
        cv2.polylines(canvas, [pts], True, color, 2)
    canvas = cv2.addWeighted(overlay, alpha, canvas, 1 - alpha, 0)

    for spot in zones.spots:
        cx, cy = spot.polygon.mean(axis=0).astype(int)
        cv2.putText(canvas, spot.spot_id, (cx - 15, cy + 5), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 2, cv2.LINE_AA)

    for det in result.detections:
        cv2.rectangle(canvas, (int(det.x1), int(det.y1)), (int(det.x2), int(det.y2)), DETECTION_COLOR, 1)

    summary = f"{result.camera_id}: free {result.free_count}/{len(result.spots)}"
    cv2.putText(canvas, summary, (10, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 0), 4, cv2.LINE_AA)
    cv2.putText(canvas, summary, (10, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2, cv2.LINE_AA)
    return canvas
