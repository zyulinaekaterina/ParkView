"""ParkView ML: определение занятости парковочных мест по кадру с камеры.

Быстрый старт::

    from parkview_ml import load_model, load_zones, detect_occupancy

    detector = load_model()                      # один раз при старте сервиса
    zones = load_zones("zones/cam-1.json")       # разметка камеры (из БД / файла)
    result = detect_occupancy(detector, frame, zones)
    result.to_dict()   # -> {"camera_id": ..., "spots": {"A-1": {"status": "free", ...}}}

Подробности — в ml/README.md.
"""

from .inference import (
    FREE,
    OCCUPIED,
    UNCOVERED,
    OccupancyResult,
    SpotResult,
    detect_occupancy,
    uncovered_result,
)
from .model import Detection, OnnxDetector, VehicleDetector, YoloDetector, load_model
from .smoothing import StatusSmoother
from .zones import CameraZones, Spot, load_zones, save_zones

__all__ = [
    "FREE",
    "OCCUPIED",
    "UNCOVERED",
    "CameraZones",
    "Detection",
    "OccupancyResult",
    "OnnxDetector",
    "Spot",
    "SpotResult",
    "StatusSmoother",
    "VehicleDetector",
    "YoloDetector",
    "detect_occupancy",
    "load_model",
    "load_zones",
    "save_zones",
    "uncovered_result",
]
