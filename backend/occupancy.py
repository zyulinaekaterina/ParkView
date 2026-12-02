from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Lock, Thread

import cv2
import numpy as np

from ml.parkview_ml import StatusSmoother, detect_occupancy, load_model, load_zones
from ml.parkview_ml.stream import LiveFrameReader
from .schema import SpotStatus

ROOT = Path(__file__).resolve().parents[1]
ML = ROOT / "ml"
FIXTURE = ML / "tests" / "fixtures"
CAMERA_ID = "mn-forest-lake"
MAX_LIVE_AGE = 20.0
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Snapshot:
    statuses: dict[str, SpotStatus]
    timestamp: float
    received: float


class OccupancyService:
    """One camera/model worker for the first ParkView vertical slice."""

    def __init__(self, mode: str = "demo", source: str = ""):
        if mode not in {"demo", "live", "off"}:
            raise ValueError("PARKVIEW_MODE must be demo, live or off")
        if mode == "live" and not source:
            raise ValueError("PARKVIEW_SOURCE is required in live mode")
        self.mode = mode
        self.source = source
        self.fixture_zones = FIXTURE / "forest_lake_zones.json"
        zones_path = (
            Path(os.environ.get("PARKVIEW_ZONES", str(ML / "zones" / "mn-forest-lake.json")))
            if mode == "live" else self.fixture_zones
        )
        self.zones = load_zones(zones_path)
        if self.zones.camera_id != CAMERA_ID:
            raise ValueError("The configured zones must use camera_id mn-forest-lake")

        self._lock = Lock()
        self._stop = Event()
        self._thread: Thread | None = None
        self._snapshot: Snapshot | None = None

    @classmethod
    def from_env(cls) -> OccupancyService:
        return cls(os.environ.get("PARKVIEW_MODE", "demo"), os.environ.get("PARKVIEW_SOURCE", ""))

    def publish(self, result) -> None:
        payload = result.to_dict()
        snapshot = Snapshot(
            {spot_id: entry["status"] for spot_id, entry in payload["spots"].items()},
            payload["timestamp"],
            time.monotonic(),
        )
        with self._lock:
            self._snapshot = snapshot

    def current(self) -> Snapshot | None:
        with self._lock:
            snapshot = self._snapshot
        if self.mode == "live" and snapshot and time.monotonic() - snapshot.received > MAX_LIVE_AGE:
            return None
        return snapshot

    def clear(self) -> None:
        with self._lock:
            self._snapshot = None

    def start(self) -> None:
        if self.mode == "demo":
            detector = load_model(str(ML / "weights" / "yolo11n.onnx"), imgsz=1280)
            frame = cv2.imdecode(np.fromfile(FIXTURE / "forest_lake.jpg", dtype=np.uint8), cv2.IMREAD_COLOR)
            if frame is None:
                raise RuntimeError("Cannot decode the ParkView demo frame")
            self.publish(detect_occupancy(detector, frame, self.zones))
        elif self.mode == "live":
            self._thread = Thread(target=self._run, name="parkview-camera", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=7)

    def _run(self) -> None:
        reader = None
        try:
            detector = load_model(str(ML / "weights" / "yolo11n.onnx"), imgsz=1280)
            smoother = StatusSmoother(min_consecutive=3)
            reader = LiveFrameReader(self.source).start()
            while not self._stop.is_set():
                frame = reader.latest(max_age_s=10)
                if frame is None:
                    self.clear()
                    smoother = StatusSmoother(min_consecutive=3)
                else:
                    self.publish(smoother.update(detect_occupancy(detector, frame, self.zones)))
                self._stop.wait(5)
        except Exception:
            self.clear()
            logger.error("Camera worker stopped; check the configured input and model")
        finally:
            if reader is not None:
                reader.stop()


def load_catalog() -> list[dict]:
    return json.loads((ROOT / "backend" / "catalog.json").read_text(encoding="utf-8"))
