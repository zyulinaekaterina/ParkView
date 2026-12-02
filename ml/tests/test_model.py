"""Тесты с настоящей моделью на кадре камеры Forest Lake (MnDOT, публичная дорожная камера).

Пропускаются, если нет весов ``ml/weights/yolo11n.onnx`` (см. ``tools/export_onnx.py``)
или не установлен onnxruntime. Сравнение с PyTorch запускается, только если установлен ultralytics
и есть ``ml/weights/yolo11n.pt``.

Запуск из папки ``ml/``::

    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

import cv2
import numpy as np

from parkview_ml import OCCUPIED, load_zones
from parkview_ml.inference import detect_occupancy
from parkview_ml.model import DEFAULT_ONNX, WEIGHTS_DIR, load_model

FIXTURES = Path(__file__).resolve().parent / "fixtures"
FRAME = FIXTURES / "forest_lake.jpg"
ZONES = FIXTURES / "forest_lake_zones.json"
DEFAULT_PT = WEIGHTS_DIR / "yolo11n.pt"

#: Что видно на кадре: фуры на A-8 и A-11, пикап на B-1, остальные 11 мест пустые.
EXPECTED_OCCUPIED = {"A-8", "A-11", "B-1"}

HAS_ORT = importlib.util.find_spec("onnxruntime") is not None
HAS_ULTRALYTICS = importlib.util.find_spec("ultralytics") is not None


def occupied(result) -> set[str]:
    return {k for k, v in result.spots.items() if v.status == OCCUPIED}


def load_fixture_frame() -> np.ndarray:
    frame = cv2.imdecode(np.fromfile(FRAME, dtype=np.uint8), cv2.IMREAD_COLOR)
    if frame is None:
        raise ValueError(f"Не удалось декодировать тестовый кадр {FRAME.name}")
    return frame


@unittest.skipUnless(HAS_ORT and DEFAULT_ONNX.exists(), "нет onnxruntime или weights/yolo11n.onnx")
class OnnxModelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.frame = load_fixture_frame()
        cls.zones = load_zones(ZONES)
        cls.detector = load_model(str(DEFAULT_ONNX), imgsz=1280)

    def test_detects_vehicles(self) -> None:
        detections = self.detector.detect(self.frame)
        self.assertGreaterEqual(len(detections), 5)
        self.assertTrue({"car", "truck", "bus"} & {d.label for d in detections})
        for d in detections:
            self.assertTrue(0 <= d.x1 < d.x2 <= 1920 and 0 <= d.y1 < d.y2 <= 1080)

    def test_forest_lake_occupancy(self) -> None:
        result = detect_occupancy(self.detector, self.frame, self.zones)
        self.assertEqual(occupied(result), EXPECTED_OCCUPIED)
        self.assertEqual(result.free_count, 11)

    def test_works_at_640(self) -> None:
        detector = load_model(str(DEFAULT_ONNX), imgsz=640)
        self.assertEqual(occupied(detect_occupancy(detector, self.frame, self.zones)), EXPECTED_OCCUPIED)


@unittest.skipUnless(
    HAS_ORT and HAS_ULTRALYTICS and DEFAULT_ONNX.exists() and DEFAULT_PT.exists(),
    "для сравнения нужны onnxruntime, ultralytics, yolo11n.onnx и yolo11n.pt",
)
class OnnxMatchesPytorchTest(unittest.TestCase):
    def test_same_boxes(self) -> None:
        frame = load_fixture_frame()
        a = load_model(str(DEFAULT_PT), imgsz=1280).detect(frame)
        b = load_model(str(DEFAULT_ONNX), imgsz=1280).detect(frame)
        self.assertEqual(len(a), len(b))

        def iou(p, q):
            ix = max(0.0, min(p[2], q[2]) - max(p[0], q[0]))
            iy = max(0.0, min(p[3], q[3]) - max(p[1], q[1]))
            union = (p[2] - p[0]) * (p[3] - p[1]) + (q[2] - q[0]) * (q[3] - q[1]) - ix * iy
            return ix * iy / union

        for d in a:
            self.assertTrue(any(iou(d.box, e.box) > 0.9 for e in b), d)


if __name__ == "__main__":
    unittest.main()
