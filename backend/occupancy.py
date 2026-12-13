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

from ml.parkview_ml import OccupancyResult, StatusSmoother, detect_occupancy, load_model, load_zones
from ml.parkview_ml.stream import CAPTURE_STOP_TIMEOUT_S, CapturedFrame, LiveFrameReader
from .schema import SpotStatus

ROOT = Path(__file__).resolve().parents[1]
ML = ROOT / "ml"
FIXTURE = ML / "tests" / "fixtures"
CAMERA_ID = "mn-forest-lake"
MAX_LIVE_AGE = 10.0
LIVE_POLL_SECONDS = 5.0
WORKER_STOP_TIMEOUT_S = CAPTURE_STOP_TIMEOUT_S + 5.0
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
            Path(os.environ.get("PARKVIEW_ZONES") or ML / "zones" / "mn-forest-lake.json")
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
        return cls(os.environ.get("PARKVIEW_MODE") or "demo", os.environ.get("PARKVIEW_SOURCE", ""))

    def publish(self, result: OccupancyResult, captured: CapturedFrame | None = None) -> None:
        payload = result.to_dict()
        snapshot = Snapshot(
            {spot_id: entry["status"] for spot_id, entry in payload["spots"].items()},
            captured.timestamp if captured is not None else payload["timestamp"],
            captured.received if captured is not None else time.monotonic(),
        )
        with self._lock:
            if not self._stop.is_set():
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
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        if self.mode == "demo" and self.current() is None:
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
        self.clear()
        if self._thread:
            self._thread.join(timeout=WORKER_STOP_TIMEOUT_S)
            if self._thread.is_alive():
                logger.error("Camera processing worker did not stop within %g seconds", WORKER_STOP_TIMEOUT_S)

    def _run(self) -> None:
        reader = None
        detector = None
        smoother = StatusSmoother(min_consecutive=3)
        last_sequence = None
        try:
            while not self._stop.is_set():
                try:
                    if reader is None:
                        reader = LiveFrameReader(self.source).start()
                    captured = reader.latest_frame(MAX_LIVE_AGE)
                    if captured is None:
                        self.clear()
                    elif captured.sequence != last_sequence:
                        if self.current() is None:
                            smoother.reset()
                        if detector is None:
                            detector = load_model(str(ML / "weights" / "yolo11n.onnx"), imgsz=1280)
                        result = detect_occupancy(detector, captured.image, self.zones)
                        last_sequence = captured.sequence
                        if time.monotonic() - captured.received <= MAX_LIVE_AGE:
                            self.publish(smoother.update(result), captured)
                except Exception:
                    self.clear()
                    detector = None
                    logger.error("Camera processing failed; retrying on the next poll")
                self._stop.wait(LIVE_POLL_SECONDS)
        finally:
            if reader is not None:
                reader.stop()


def load_catalog() -> list[dict]:
    return json.loads((ROOT / "backend" / "catalog.json").read_text(encoding="utf-8"))
