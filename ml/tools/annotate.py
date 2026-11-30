"""Простая разметка парковочных мест мышкой.

Запуск из папки ``ml/``::

    python tools/annotate.py --source data/yard.jpg --camera-id yard-cam-1 --out zones/yard-cam-1.json
    python tools/annotate.py --source rtsp://... --camera-id cam-1 --out zones/cam-1.json --save-frame data/cam-1.jpg

``--source`` — картинка, видео (берётся первый кадр) или URL потока.
Если файл ``--out`` уже есть, разметка загружается и её можно дополнять.

Управление:
    ЛКМ          — поставить точку; после 4-й точки место создаётся автоматически
    Enter        — замкнуть полигон раньше (если точек ≥ 3)
    ПКМ          — удалить место под курсором (или сбросить недоставленные точки)
    z            — отменить последнюю точку / последнее место
    n / p        — следующий / предыдущий ряд (буква в id: A → B → C ...)
    s            — сохранить JSON
    q или Esc    — выйти (несохранённые изменения будут потеряны — сохраните через s)

id мест генерируются как ``<ряд>-<номер>``: A-1, A-2, ..., B-1 ...
Это совпадает с форматом id мест на фронтенде (``Spot.id``).
"""

from __future__ import annotations

import argparse
import os
import re
import string
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from parkview_ml.stream import grab_one_frame  # noqa: E402
from parkview_ml.zones import CameraZones, Spot, load_zones, save_zones  # noqa: E402

WINDOW = "ParkView annotate"
MAX_W, MAX_H = 1400, 850
HELP = "LMB point | Enter close | RMB delete | z undo | n/p row | s save | q quit"


class Annotator:
    def __init__(self, frame: np.ndarray, zones: CameraZones, out_path: str, points_per_spot: int) -> None:
        self.frame = frame
        self.zones = zones
        self.out_path = out_path
        self.points_per_spot = points_per_spot
        self.current: list[tuple[float, float]] = []
        self.row_index = 0
        self.dirty = False
        self.message = ""
        h, w = frame.shape[:2]
        self.scale = min(1.0, MAX_W / w, MAX_H / h)

    # --- id мест ---------------------------------------------------------
    @property
    def row(self) -> str:
        return string.ascii_uppercase[self.row_index % 26]

    def next_spot_id(self) -> str:
        used = [int(m.group(1)) for s in self.zones.spots if (m := re.fullmatch(rf"{self.row}-(\d+)", s.spot_id))]
        return f"{self.row}-{max(used, default=0) + 1}"

    # --- действия ----------------------------------------------------------
    def add_point(self, x: float, y: float) -> None:
        self.current.append((x, y))
        if len(self.current) >= self.points_per_spot:
            self.close_polygon()

    def close_polygon(self) -> None:
        if len(self.current) < 3:
            self.message = "Нужно минимум 3 точки"
            return
        spot_id = self.next_spot_id()
        self.zones.spots.append(Spot(spot_id, np.array(self.current, dtype=np.float32)))
        self.current = []
        self.dirty = True
        self.message = f"Добавлено место {spot_id}"

    def delete_at(self, x: float, y: float) -> None:
        if self.current:
            self.current = []
            return
        for spot in reversed(self.zones.spots):
            if cv2.pointPolygonTest(spot.polygon.reshape(-1, 1, 2), (x, y), False) >= 0:
                self.zones.spots.remove(spot)
                self.dirty = True
                self.message = f"Удалено место {spot.spot_id}"
                return

    def undo(self) -> None:
        if self.current:
            self.current.pop()
        elif self.zones.spots:
            removed = self.zones.spots.pop()
            self.dirty = True
            self.message = f"Удалено место {removed.spot_id}"

    def save(self) -> None:
        save_zones(self.zones, self.out_path)
        self.dirty = False
        self.message = f"Сохранено: {self.out_path} ({len(self.zones.spots)} мест)"
        print(self.message)

    # --- отрисовка ---------------------------------------------------------
    def render(self) -> np.ndarray:
        canvas = self.frame.copy()
        overlay = canvas.copy()
        for spot in self.zones.spots:
            pts = spot.polygon.astype(np.int32)
            cv2.fillPoly(overlay, [pts], (80, 200, 80))
            cv2.polylines(canvas, [pts], True, (80, 200, 80), 2)
        canvas = cv2.addWeighted(overlay, 0.25, canvas, 0.75, 0)
        for spot in self.zones.spots:
            cx, cy = spot.polygon.mean(axis=0).astype(int)
            cv2.putText(canvas, spot.spot_id, (cx - 15, cy + 5), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2, cv2.LINE_AA)
        for i, (x, y) in enumerate(self.current):
            cv2.circle(canvas, (int(x), int(y)), 4, (0, 200, 255), -1)
            if i:
                px, py = self.current[i - 1]
                cv2.line(canvas, (int(px), int(py)), (int(x), int(y)), (0, 200, 255), 2)

        if self.scale != 1.0:
            canvas = cv2.resize(canvas, None, fx=self.scale, fy=self.scale, interpolation=cv2.INTER_AREA)
        status = f"row {self.row} | next {self.next_spot_id()} | spots {len(self.zones.spots)}{' *' if self.dirty else ''}"
        for i, text in enumerate((HELP, status)):
            y = 22 + i * 24
            cv2.putText(canvas, text, (8, y), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 0, 0), 4, cv2.LINE_AA)
            cv2.putText(canvas, text, (8, y), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
        return canvas

    def on_mouse(self, event: int, x: int, y: int, *_: object) -> None:
        fx, fy = x / self.scale, y / self.scale  # обратно в координаты исходного кадра
        if event == cv2.EVENT_LBUTTONDOWN:
            self.add_point(fx, fy)
        elif event == cv2.EVENT_RBUTTONDOWN:
            self.delete_at(fx, fy)

    def run(self) -> None:
        cv2.namedWindow(WINDOW, cv2.WINDOW_AUTOSIZE)
        cv2.setMouseCallback(WINDOW, self.on_mouse)
        while True:
            cv2.imshow(WINDOW, self.render())
            key = cv2.waitKey(30) & 0xFF
            if self.message:
                print(self.message)
                self.message = ""
            if key in (ord("q"), 27):
                if self.dirty:
                    print("Выход без сохранения последних изменений.")
                break
            if cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) < 1:
                break
            if key in (13, 10):
                self.close_polygon()
            elif key == ord("z"):
                self.undo()
            elif key == ord("n"):
                self.row_index += 1
            elif key == ord("p"):
                self.row_index = max(0, self.row_index - 1)
            elif key == ord("s"):
                self.save()
        cv2.destroyAllWindows()


def main() -> None:
    parser = argparse.ArgumentParser(description="Разметка парковочных мест на кадре камеры")
    parser.add_argument("--source", required=True, help="Картинка, видео или URL потока")
    parser.add_argument("--camera-id", required=True, help="id камеры (как в БД)")
    parser.add_argument("--out", required=True, help="Куда сохранить JSON разметки")
    parser.add_argument("--points", type=int, default=4, help="Сколько точек у места (по умолчанию 4)")
    parser.add_argument("--save-frame", help="Сохранить взятый кадр в файл (удобно для потоков)")
    args = parser.parse_args()

    frame = grab_one_frame(args.source)
    h, w = frame.shape[:2]
    if args.save_frame:
        os.makedirs(os.path.dirname(os.path.abspath(args.save_frame)), exist_ok=True)
        cv2.imwrite(args.save_frame, frame)

    if os.path.isfile(args.out):
        zones = load_zones(args.out).scaled_to(w, h)
        print(f"Загружена существующая разметка: {len(zones.spots)} мест")
    else:
        zones = CameraZones(args.camera_id, (w, h), [])

    Annotator(frame, zones, args.out, max(3, args.points)).run()


if __name__ == "__main__":
    main()
