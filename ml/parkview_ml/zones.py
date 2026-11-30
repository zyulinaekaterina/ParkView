"""Разметка камеры: какие парковочные места видны и где они на кадре.

Разметка хранится в JSON (в БД — например, в поле ``zones`` у камеры)::

    {
      "camera_id": "alpha-cam-2",
      "frame_size": [1920, 1080],
      "spots": [
        {"spot_id": "B-1", "polygon": [[412, 610], [530, 598], [560, 700], [430, 715]]},
        {"spot_id": "B-2", "polygon": [[530, 598], [650, 590], [680, 690], [560, 700]]}
      ]
    }

* ``frame_size`` — ``[ширина, высота]`` кадра, на котором размечали. Если камера
  потом отдаёт другое разрешение, координаты пересчитываются пропорционально.
* ``polygon`` — вершины места в пикселях, по порядку обхода (обычно 4 точки).
* ``spot_id`` — тот же id, что у места на фронтенде (``Spot.id``, например ``"B-6"``).

Создать такой файл можно утилитой ``ml/tools/annotate.py``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np


@dataclass
class Spot:
    """Одно парковочное место на кадре.

    Attributes:
        spot_id: Идентификатор места (совпадает с ``Spot.id`` на фронтенде).
        polygon: Массив ``(N, 2) float32`` вершин в пикселях кадра.
    """

    spot_id: str
    polygon: np.ndarray

    def to_dict(self) -> dict[str, Any]:
        return {"spot_id": self.spot_id, "polygon": [[round(float(x), 1), round(float(y), 1)] for x, y in self.polygon]}


@dataclass
class CameraZones:
    """Вся разметка одной камеры.

    Attributes:
        camera_id: Идентификатор камеры.
        frame_size: ``(ширина, высота)`` кадра, на котором делалась разметка.
        spots: Список мест.
    """

    camera_id: str
    frame_size: tuple[int, int]
    spots: list[Spot] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CameraZones":
        """Собрать разметку из словаря (распарсенного JSON) с проверкой формата.

        Raises:
            ValueError: если формат неверный (нет полей, полигон < 3 точек,
                повторяющиеся ``spot_id`` и т.п.).
        """
        try:
            camera_id = str(data["camera_id"])
            width, height = (int(v) for v in data["frame_size"])
            raw_spots = data["spots"]
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"Неверный формат разметки: {exc}") from exc
        if width <= 0 or height <= 0:
            raise ValueError("frame_size должен быть положительным")

        spots: list[Spot] = []
        seen: set[str] = set()
        for i, raw in enumerate(raw_spots):
            spot_id = str(raw.get("spot_id", "")).strip()
            if not spot_id:
                raise ValueError(f"У места #{i} нет spot_id")
            if spot_id in seen:
                raise ValueError(f"spot_id '{spot_id}' повторяется")
            seen.add(spot_id)
            polygon = np.asarray(raw.get("polygon"), dtype=np.float32)
            if polygon.ndim != 2 or polygon.shape[1] != 2 or len(polygon) < 3:
                raise ValueError(f"У места '{spot_id}' polygon должен быть списком из >= 3 точек [x, y]")
            spots.append(Spot(spot_id, polygon))
        return cls(camera_id, (width, height), spots)

    def to_dict(self) -> dict[str, Any]:
        """Сериализовать обратно в JSON-совместимый словарь."""
        return {
            "camera_id": self.camera_id,
            "frame_size": list(self.frame_size),
            "spots": [s.to_dict() for s in self.spots],
        }

    def scaled_to(self, frame_width: int, frame_height: int) -> "CameraZones":
        """Вернуть копию разметки, пересчитанную под другое разрешение кадра."""
        if (frame_width, frame_height) == tuple(self.frame_size):
            return self
        sx = frame_width / self.frame_size[0]
        sy = frame_height / self.frame_size[1]
        scale = np.array([sx, sy], dtype=np.float32)
        return CameraZones(
            self.camera_id,
            (frame_width, frame_height),
            [Spot(s.spot_id, s.polygon * scale) for s in self.spots],
        )

    @property
    def spot_ids(self) -> list[str]:
        return [s.spot_id for s in self.spots]


def load_zones(source: str | Path | dict[str, Any]) -> CameraZones:
    """Загрузить разметку из JSON-файла, JSON-строки или уже распарсенного словаря.

    Args:
        source: Путь к файлу ``.json``, строка с JSON или ``dict``.

    Returns:
        :class:`CameraZones`.
    """
    if isinstance(source, dict):
        return CameraZones.from_dict(source)
    text = str(source)
    if text.lstrip().startswith("{"):
        return CameraZones.from_dict(json.loads(text))
    with open(source, encoding="utf-8") as fh:
        return CameraZones.from_dict(json.load(fh))


def save_zones(zones: CameraZones, path: str | Path) -> None:
    """Сохранить разметку в JSON-файл (UTF-8, с отступами)."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(zones.to_dict(), fh, ensure_ascii=False, indent=2)
