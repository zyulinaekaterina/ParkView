"""Основная логика: кадр + разметка + модель → статус каждого места.

Алгоритм:

1. Детектор находит на кадре машины (боксы).
2. Для каждого места считаем ``score`` — какую долю площади полигона места
   закрывает *нижняя часть* бокса машины (по умолчанию нижние 50% высоты).
   Нижнюю часть берём потому, что камера смотрит под углом: крыша машины
   «залезает» на место позади, а колёса и низ кузова стоят на своём месте.
   Каждая машина засчитывается только одному месту — тому, которое она перекрывает
   сильнее всего (иначе бокс фуры, стоящей по диагонали, «занимает» соседние косые места).
3. Если ``score >= threshold`` — место ``occupied``, иначе ``free``.
4. Если кадра нет (камера офлайн) — все места ``uncovered``.

Статусы совпадают с типом ``SpotStatus`` на фронтенде:
``"free" | "occupied" | "uncovered"``.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np

from .model import Detection, VehicleDetector
from .zones import CameraZones

FREE = "free"
OCCUPIED = "occupied"
UNCOVERED = "uncovered"

#: Порог доли перекрытия места машиной, начиная с которого место занято.
DEFAULT_THRESHOLD = 0.30
#: Какая доля высоты бокса (снизу) считается «опорой» машины.
DEFAULT_BOTTOM_FRACTION = 0.5


@dataclass
class SpotResult:
    """Результат по одному месту.

    Attributes:
        status: ``"free"``, ``"occupied"`` или ``"uncovered"``.
        score: Доля площади места, закрытая машиной (0..1); ``None`` для ``uncovered``.
    """

    status: str
    score: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"status": self.status, "score": None if self.score is None else round(self.score, 3)}


@dataclass
class OccupancyResult:
    """Результат обработки одного кадра одной камеры.

    Attributes:
        camera_id: Идентификатор камеры.
        timestamp: Unix-время обработки кадра (секунды).
        spots: ``{spot_id: SpotResult}``.
        detections: Найденные машины (для отладки и визуализации, в БД хранить не нужно).
    """

    camera_id: str
    timestamp: float
    spots: dict[str, SpotResult]
    detections: list[Detection] = field(default_factory=list)

    @property
    def free_count(self) -> int:
        return sum(1 for s in self.spots.values() if s.status == FREE)

    @property
    def covered_count(self) -> int:
        """Сколько мест камера сейчас реально видит (не ``uncovered``)."""
        return sum(1 for s in self.spots.values() if s.status != UNCOVERED)

    def to_dict(self) -> dict[str, Any]:
        """JSON-совместимый словарь — то, что удобно отдавать бэкенду / писать в БД.

        Пример::

            {
              "camera_id": "alpha-cam-2",
              "timestamp": 1764072000.0,
              "free": 3, "covered": 10, "total": 12,
              "spots": {"B-1": {"status": "occupied", "score": 0.82}, ...}
            }
        """
        return {
            "camera_id": self.camera_id,
            "timestamp": round(self.timestamp, 3),
            "free": self.free_count,
            "covered": self.covered_count,
            "total": len(self.spots),
            "spots": {sid: r.to_dict() for sid, r in self.spots.items()},
        }


def _polygon_area(poly: np.ndarray) -> float:
    return float(abs(cv2.contourArea(poly.astype(np.float32))))


def spot_coverage(
    polygon: np.ndarray,
    box: tuple[float, float, float, float],
    bottom_fraction: float = DEFAULT_BOTTOM_FRACTION,
) -> float:
    """Доля площади места, которую закрывает нижняя часть бокса машины.

    Args:
        polygon: ``(N, 2)`` вершины места.
        box: ``(x1, y1, x2, y2)`` бокс машины.
        bottom_fraction: Какую долю высоты бокса (снизу) учитывать, 0..1.

    Returns:
        Число от 0 до 1.
    """
    x1, y1, x2, y2 = box
    top = y2 - (y2 - y1) * bottom_fraction
    rect = np.array([[x1, top], [x2, top], [x2, y2], [x1, y2]], dtype=np.float32)
    # Места почти всегда выпуклые четырёхугольники; на всякий случай берём выпуклую оболочку.
    hull = cv2.convexHull(polygon.astype(np.float32))
    spot_area = _polygon_area(hull)
    if spot_area <= 0:
        return 0.0
    inter_area, _ = cv2.intersectConvexConvex(hull, rect)
    return float(max(0.0, min(1.0, inter_area / spot_area)))


def uncovered_result(zones: CameraZones, timestamp: float | None = None) -> OccupancyResult:
    """Результат «камера не видит ничего»: все места ``uncovered``.

    Использовать, когда кадр получить не удалось (камера офлайн, поток оборвался).
    """
    return OccupancyResult(
        camera_id=zones.camera_id,
        timestamp=time.time() if timestamp is None else timestamp,
        spots={sid: SpotResult(UNCOVERED) for sid in zones.spot_ids},
    )


def occupancy_from_detections(
    detections: list[Detection],
    zones: CameraZones,
    threshold: float = DEFAULT_THRESHOLD,
    bottom_fraction: float = DEFAULT_BOTTOM_FRACTION,
    timestamp: float | None = None,
    one_spot_per_vehicle: bool = True,
) -> OccupancyResult:
    """Посчитать статусы мест по уже готовым детекциям (без вызова модели).

    Полезно для тестов и если детекция делается где-то ещё.
    ``zones`` должны быть в тех же координатах, что и детекции.

    Args:
        one_spot_per_vehicle: Если ``True`` (по умолчанию), каждая машина «занимает» только одно
            место — то, которое её бокс перекрывает сильнее всего. Иначе бокс машины, стоящей
            по диагонали, накрывает соседние косые места, и они ложно становятся занятыми.
            ``False`` — старое поведение: место занято, если его перекрывает любой бокс.
    """
    scores = {spot.spot_id: 0.0 for spot in zones.spots}
    for det in detections:
        coverage = {spot.spot_id: spot_coverage(spot.polygon, det.box, bottom_fraction) for spot in zones.spots}
        if not coverage:
            break
        if one_spot_per_vehicle:
            best = max(coverage, key=coverage.get)
            coverage = {best: coverage[best]}
        for spot_id, value in coverage.items():
            scores[spot_id] = max(scores[spot_id], value)
    spots = {sid: SpotResult(OCCUPIED if s >= threshold else FREE, s) for sid, s in scores.items()}
    return OccupancyResult(
        camera_id=zones.camera_id,
        timestamp=time.time() if timestamp is None else timestamp,
        spots=spots,
        detections=list(detections),
    )


def detect_occupancy(
    detector: VehicleDetector,
    frame: np.ndarray | None,
    zones: CameraZones,
    threshold: float = DEFAULT_THRESHOLD,
    bottom_fraction: float = DEFAULT_BOTTOM_FRACTION,
    one_spot_per_vehicle: bool = True,
) -> OccupancyResult:
    """Главная функция: определить занятость мест на одном кадре.

    Args:
        detector: Модель из :func:`parkview_ml.load_model` (или любой объект с ``detect(frame)``).
        frame: Кадр BGR ``(H, W, 3) uint8``. ``None`` — кадра нет, вернутся ``uncovered``.
        zones: Разметка этой камеры (:func:`parkview_ml.load_zones`).
        threshold: Порог доли перекрытия для статуса ``occupied``.
        bottom_fraction: Доля высоты бокса снизу, которая считается опорой машины.
        one_spot_per_vehicle: Одна машина занимает не больше одного места
            (см. :func:`occupancy_from_detections`).

    Returns:
        :class:`OccupancyResult`; ``result.to_dict()`` — готовый JSON.

    Пример::

        detector = load_model()
        zones = load_zones("cam-1.json")
        ok, frame = cv2.VideoCapture("rtsp://...").read()
        print(detect_occupancy(detector, frame if ok else None, zones).to_dict())
    """
    if frame is None or frame.size == 0:
        return uncovered_result(zones)
    height, width = frame.shape[:2]
    scaled = zones.scaled_to(width, height)
    detections = detector.detect(frame)
    return occupancy_from_detections(
        detections, scaled, threshold, bottom_fraction, one_spot_per_vehicle=one_spot_per_vehicle
    )
