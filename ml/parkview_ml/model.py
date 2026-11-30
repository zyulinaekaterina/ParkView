"""Загрузка модели-детектора машин и единый интерфейс детекции.

Остальной код (``inference.py``) работает не с конкретной нейросетью, а с
интерфейсом :class:`VehicleDetector`: «дай кадр — получи список боксов машин».
Поэтому модель можно заменить (другая YOLO, RT-DETR, свой классификатор),
не трогая логику подсчёта мест.

Модель — YOLO11n от Ultralytics, обученная на COCO (~2.6 млн параметров).
Лицензия Ultralytics — AGPL-3.0. Есть два способа её запускать:

* :class:`OnnxDetector` — файл ``.onnx`` через onnxruntime. Нужны только numpy, opencv
  и onnxruntime (~20 МБ), torch не нужен. **Рекомендуется для сервера.**
  Файл получают один раз скриптом ``tools/export_onnx.py``.
* :class:`YoloDetector` — файл ``.pt`` через пакет ultralytics (тянет torch, ~300 МБ).
  Удобно для экспериментов: ``yolo11n.pt`` скачивается автоматически.

:func:`load_model` выбирает реализацию по расширению файла весов.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Protocol

import cv2
import numpy as np

#: Классы COCO, которые считаем «машиной на месте»: car, motorcycle, bus, truck.
COCO_VEHICLE_CLASSES: dict[int, str] = {2: "car", 3: "motorcycle", 5: "bus", 7: "truck"}

#: Папка с весами по умолчанию: ``ml/weights``.
WEIGHTS_DIR = Path(__file__).resolve().parent.parent / "weights"
DEFAULT_ONNX = WEIGHTS_DIR / "yolo11n.onnx"
DEFAULT_PT = "yolo11n.pt"


def default_weights() -> str:
    """``ml/weights/yolo11n.onnx``, если он есть, иначе ``yolo11n.pt`` (скачается ultralytics)."""
    return str(DEFAULT_ONNX) if DEFAULT_ONNX.exists() else DEFAULT_PT


@dataclass(frozen=True)
class Detection:
    """Одна найденная машина.

    Attributes:
        x1, y1, x2, y2: Бокс в пикселях исходного кадра (левый верх, правый низ).
        confidence: Уверенность модели, 0..1.
        label: Класс объекта (``"car"``, ``"truck"``, ...).
    """

    x1: float
    y1: float
    x2: float
    y2: float
    confidence: float
    label: str

    @property
    def box(self) -> tuple[float, float, float, float]:
        return self.x1, self.y1, self.x2, self.y2


class VehicleDetector(Protocol):
    """Интерфейс детектора: любой объект с методом ``detect(frame)``.

    ``frame`` — изображение BGR в формате numpy ``(H, W, 3) uint8``
    (ровно то, что отдаёт ``cv2.VideoCapture.read()`` / ``cv2.imread``).
    """

    def detect(self, frame: np.ndarray) -> list[Detection]: ...


class OnnxDetector:
    """YOLO в формате ONNX через onnxruntime — без torch и ultralytics.

    Повторяет предобработку и постобработку Ultralytics: letterbox до ``imgsz``
    (кратно 32, серые поля), RGB, 0..1; на выходе — фильтр по классам транспорта,
    порогу уверенности и NMS. Создавайте через :func:`load_model`.
    """

    STRIDE = 32
    PAD_VALUE = 114

    def __init__(
        self,
        weights: str,
        imgsz: int = 640,
        conf: float = 0.25,
        iou: float = 0.7,
        classes: Iterable[int] = COCO_VEHICLE_CLASSES,
        providers: list[str] | None = None,
    ) -> None:
        try:
            import onnxruntime as ort
        except ImportError as exc:  # pragma: no cover
            raise ImportError("Не установлен onnxruntime: pip install -r ml/requirements.txt") from exc
        self.session = ort.InferenceSession(weights, providers=providers or ["CPUExecutionProvider"])
        self.input_name = self.session.get_inputs()[0].name
        self.imgsz = imgsz
        self.conf = conf
        self.iou = iou
        self.classes = {int(c): COCO_VEHICLE_CLASSES.get(int(c), str(c)) for c in classes}

    def _letterbox(self, frame: np.ndarray) -> tuple[np.ndarray, float, tuple[float, float]]:
        h, w = frame.shape[:2]
        scale = min(self.imgsz / h, self.imgsz / w)
        new_w, new_h = round(w * scale), round(h * scale)
        # Минимальный прямоугольник, кратный 32 (как rect-инференс в Ultralytics).
        pad_w = (self.STRIDE - new_w % self.STRIDE) % self.STRIDE
        pad_h = (self.STRIDE - new_h % self.STRIDE) % self.STRIDE
        resized = cv2.resize(frame, (new_w, new_h), interpolation=cv2.INTER_LINEAR) if (new_w, new_h) != (w, h) else frame
        left, top = pad_w // 2, pad_h // 2
        padded = cv2.copyMakeBorder(
            resized, top, pad_h - top, left, pad_w - left, cv2.BORDER_CONSTANT, value=(self.PAD_VALUE,) * 3
        )
        return padded, scale, (left, top)

    def detect(self, frame: np.ndarray) -> list[Detection]:
        """Найти машины на кадре BGR ``(H, W, 3) uint8``; боксы — в координатах исходного кадра."""
        img, scale, (pad_x, pad_y) = self._letterbox(frame)
        blob = np.ascontiguousarray(img[:, :, ::-1].transpose(2, 0, 1)[None], dtype=np.float32) / 255.0
        out = self.session.run(None, {self.input_name: blob})[0][0]  # (4 + 80, N)
        preds = out.T
        class_ids = np.fromiter(self.classes, dtype=int)
        scores_all = preds[:, 4 + class_ids]
        best = scores_all.argmax(axis=1)
        scores = scores_all[np.arange(len(preds)), best]
        keep = scores >= self.conf
        if not keep.any():
            return []
        preds, scores, cls = preds[keep], scores[keep], class_ids[best[keep]]
        cx, cy, bw, bh = preds[:, 0], preds[:, 1], preds[:, 2], preds[:, 3]
        x1 = (cx - bw / 2 - pad_x) / scale
        y1 = (cy - bh / 2 - pad_y) / scale
        x2 = (cx + bw / 2 - pad_x) / scale
        y2 = (cy + bh / 2 - pad_y) / scale
        h, w = frame.shape[:2]
        x1, x2 = np.clip(x1, 0, w), np.clip(x2, 0, w)
        y1, y2 = np.clip(y1, 0, h), np.clip(y2, 0, h)
        boxes_xywh = np.stack([x1, y1, x2 - x1, y2 - y1], axis=1)
        idx = cv2.dnn.NMSBoxesBatched(boxes_xywh.tolist(), scores.tolist(), cls.tolist(), self.conf, self.iou)
        return [
            Detection(float(x1[i]), float(y1[i]), float(x2[i]), float(y2[i]), float(scores[i]), self.classes[int(cls[i])])
            for i in np.asarray(idx).reshape(-1)
        ]

    def warmup(self, size: tuple[int, int] = (720, 1280)) -> None:
        """Прогнать пустой кадр (необязательно)."""
        self.detect(np.zeros((*size, 3), dtype=np.uint8))


class YoloDetector:
    """Обёртка над Ultralytics YOLO (файлы ``.pt``), возвращающая только транспорт.

    Создавайте через :func:`load_model`, а не напрямую.
    """

    def __init__(
        self,
        weights: str = DEFAULT_PT,
        device: str = "cpu",
        imgsz: int = 640,
        conf: float = 0.25,
        classes: Iterable[int] = COCO_VEHICLE_CLASSES,
    ) -> None:
        try:
            from ultralytics import YOLO
        except ImportError as exc:  # pragma: no cover
            raise ImportError(
                "Для .pt нужен ultralytics: pip install -r ml/requirements-export.txt "
                "(или используйте .onnx — см. tools/export_onnx.py)"
            ) from exc

        self.model = YOLO(weights)
        self.device = device
        self.imgsz = imgsz
        self.conf = conf
        self.classes = list(classes)

    def detect(self, frame: np.ndarray) -> list[Detection]:
        """Найти машины на кадре BGR ``(H, W, 3) uint8``; боксы — в координатах исходного кадра."""
        results = self.model.predict(
            frame,
            imgsz=self.imgsz,
            conf=self.conf,
            classes=self.classes,
            device=self.device,
            verbose=False,
        )
        detections: list[Detection] = []
        names = self.model.names
        for result in results:
            boxes = result.boxes
            if boxes is None:
                continue
            xyxy = boxes.xyxy.cpu().numpy()
            confs = boxes.conf.cpu().numpy()
            cls_ids = boxes.cls.cpu().numpy().astype(int)
            for (x1, y1, x2, y2), c, cls_id in zip(xyxy, confs, cls_ids):
                detections.append(
                    Detection(float(x1), float(y1), float(x2), float(y2), float(c), str(names[cls_id]))
                )
        return detections

    def warmup(self, size: tuple[int, int] = (720, 1280)) -> None:
        """Прогнать пустой кадр (необязательно)."""
        self.detect(np.zeros((*size, 3), dtype=np.uint8))


def load_model(
    weights: str | None = None,
    device: str = "cpu",
    imgsz: int = 640,
    conf: float = 0.25,
    warmup: bool = False,
) -> OnnxDetector | YoloDetector:
    """Загрузить детектор машин в память. Вызывать один раз при старте сервиса.

    Args:
        weights: Путь к весам. ``.onnx`` → :class:`OnnxDetector` (без torch),
            иначе → :class:`YoloDetector` (ultralytics). По умолчанию ``ml/weights/yolo11n.onnx``,
            если файл есть, иначе ``yolo11n.pt``.
        device: Только для ``.pt``: ``"cpu"``, ``"cuda"``/``"0"`` или ``"mps"``.
        imgsz: Размер входа сети. 640 — по умолчанию; 1280 заметно лучше находит мелкие/дальние
            машины (на Forest Lake 12 машин против 7), но в ~3 раза медленнее.
        conf: Порог уверенности детекции.
        warmup: Сделать прогревочный прогон.

    Returns:
        Детектор с методом ``detect(frame) -> list[Detection]``.
    """
    weights = weights or default_weights()
    if str(weights).lower().endswith(".onnx"):
        detector: OnnxDetector | YoloDetector = OnnxDetector(weights, imgsz=imgsz, conf=conf)
    else:
        detector = YoloDetector(weights=weights, device=device, imgsz=imgsz, conf=conf)
    if warmup:
        detector.warmup()
    return detector
