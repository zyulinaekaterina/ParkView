"""Тесты логики без нейросети: разметка, подсчёт мест, сглаживание, чтение видео.

Запуск из папки ``ml/``::

    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

import cv2
import numpy as np

from parkview_ml import (
    FREE,
    OCCUPIED,
    UNCOVERED,
    CameraZones,
    Detection,
    StatusSmoother,
    detect_occupancy,
    load_zones,
    save_zones,
)
from parkview_ml.inference import occupancy_from_detections, spot_coverage
from parkview_ml.stream import (
    OPEN_TIMEOUT_MS,
    READ_TIMEOUT_MS,
    CapturedFrame,
    LiveFrameReader,
    _open,
    grab_one_frame,
    iter_file_frames,
    iter_frames,
)

EXAMPLE_ZONES = Path(__file__).resolve().parent.parent / "examples" / "zones_example.json"


class FakeDetector:
    """Детектор-заглушка: всегда возвращает заданные боксы."""

    def __init__(self, detections: list[Detection]) -> None:
        self.detections = detections

    def detect(self, frame: np.ndarray) -> list[Detection]:
        return self.detections


def car(x1: float, y1: float, x2: float, y2: float, label: str = "car") -> Detection:
    return Detection(x1, y1, x2, y2, 0.9, label)


class ZonesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.zones = load_zones(EXAMPLE_ZONES)

    def test_load_example(self) -> None:
        self.assertEqual(self.zones.camera_id, "alpha-cam-2")
        self.assertEqual(self.zones.frame_size, (1920, 1080))
        self.assertEqual(self.zones.spot_ids, ["B-1", "B-2", "B-3"])

    def test_load_from_dict_and_string(self) -> None:
        data = json.loads(EXAMPLE_ZONES.read_text(encoding="utf-8"))
        self.assertEqual(load_zones(data).to_dict(), self.zones.to_dict())
        self.assertEqual(load_zones(json.dumps(data)).to_dict(), self.zones.to_dict())

    def test_roundtrip_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sub" / "zones.json"
            save_zones(self.zones, path)
            self.assertEqual(load_zones(path).to_dict(), self.zones.to_dict())

    def test_scaled_to(self) -> None:
        half = self.zones.scaled_to(960, 540)
        np.testing.assert_allclose(half.spots[0].polygon, self.zones.spots[0].polygon / 2)
        self.assertIs(self.zones.scaled_to(1920, 1080), self.zones)

    def test_validation_errors(self) -> None:
        bad = [
            {"camera_id": "x", "frame_size": [10, 10], "spots": [{"spot_id": "a", "polygon": [[0, 0], [1, 1]]}]},
            {
                "camera_id": "x",
                "frame_size": [10, 10],
                "spots": [
                    {"spot_id": "a", "polygon": [[0, 0], [1, 0], [0, 1]]},
                    {"spot_id": "a", "polygon": [[0, 0], [1, 0], [0, 1]]},
                ],
            },
            {"camera_id": "x", "frame_size": [0, 10], "spots": []},
            {"camera_id": "x", "spots": []},
            {"camera_id": "x", "frame_size": [10, 10], "spots": [{"polygon": [[0, 0], [1, 0], [0, 1]]}]},
        ]
        for data in bad:
            with self.subTest(data=data), self.assertRaises(ValueError):
                load_zones(data)


class InferenceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.zones = load_zones(EXAMPLE_ZONES)
        self.frame = np.zeros((1080, 1920, 3), np.uint8)

    def test_spot_coverage_bounds(self) -> None:
        square = np.array([[0, 0], [10, 0], [10, 10], [0, 10]], np.float32)
        self.assertAlmostEqual(spot_coverage(square, (0, 0, 10, 10), bottom_fraction=1.0), 1.0, places=3)
        self.assertAlmostEqual(spot_coverage(square, (0, 0, 10, 10), bottom_fraction=0.5), 0.5, places=3)
        self.assertEqual(spot_coverage(square, (20, 20, 30, 30)), 0.0)

    def test_occupied_and_free(self) -> None:
        detector = FakeDetector([car(400, 500, 570, 720), car(660, 650, 700, 700)])
        result = detect_occupancy(detector, self.frame, self.zones)
        self.assertEqual(result.spots["B-1"].status, OCCUPIED)
        self.assertEqual(result.spots["B-2"].status, FREE)
        self.assertEqual(result.spots["B-3"].status, FREE)
        payload = result.to_dict()
        self.assertEqual((payload["free"], payload["covered"], payload["total"]), (2, 3, 3))
        json.dumps(payload)  # сериализуется без ошибок

    def test_frame_resolution_differs_from_zones(self) -> None:
        half = np.zeros((540, 960, 3), np.uint8)
        result = detect_occupancy(FakeDetector([car(200, 250, 285, 360)]), half, self.zones)
        self.assertEqual(result.spots["B-1"].status, OCCUPIED)

    def test_no_frame_means_uncovered(self) -> None:
        result = detect_occupancy(FakeDetector([]), None, self.zones)
        self.assertTrue(all(s.status == UNCOVERED for s in result.spots.values()))
        self.assertEqual(result.to_dict()["covered"], 0)

    def test_one_vehicle_occupies_one_spot(self) -> None:
        # Два соседних места, бокс машины накрывает оба, но одно сильнее.
        zones = CameraZones.from_dict(
            {
                "camera_id": "c",
                "frame_size": [100, 100],
                "spots": [
                    {"spot_id": "L", "polygon": [[0, 0], [50, 0], [50, 100], [0, 100]]},
                    {"spot_id": "R", "polygon": [[50, 0], [100, 0], [100, 100], [50, 100]]},
                ],
            }
        )
        wide = [car(0, 0, 90, 100)]
        one = occupancy_from_detections(wide, zones, bottom_fraction=1.0)
        self.assertEqual((one.spots["L"].status, one.spots["R"].status), (OCCUPIED, FREE))
        many = occupancy_from_detections(wide, zones, bottom_fraction=1.0, one_spot_per_vehicle=False)
        self.assertEqual((many.spots["L"].status, many.spots["R"].status), (OCCUPIED, OCCUPIED))


class SmoothingTest(unittest.TestCase):
    def setUp(self) -> None:
        self.zones = load_zones(EXAMPLE_ZONES)
        self.occupied = occupancy_from_detections([car(400, 500, 570, 720)], self.zones)
        self.free = occupancy_from_detections([], self.zones)

    def test_needs_consecutive_frames(self) -> None:
        smoother = StatusSmoother(3)
        seq = [self.occupied, self.free, self.free, self.occupied, self.free, self.free, self.free]
        statuses = [smoother.update(r).spots["B-1"].status for r in seq]
        self.assertEqual(statuses, [OCCUPIED] * 6 + [FREE])

    def test_uncovered_applies_immediately(self) -> None:
        smoother = StatusSmoother(3)
        smoother.update(self.occupied)
        offline = smoother.update(detect_occupancy(FakeDetector([]), None, self.zones))
        self.assertEqual(offline.spots["B-1"].status, UNCOVERED)
        back = smoother.update(self.free)
        self.assertEqual(back.spots["B-1"].status, FREE)

    def test_invalid_min_consecutive(self) -> None:
        with self.assertRaises(ValueError):
            StatusSmoother(0)


class StreamTest(unittest.TestCase):
    def test_network_capture_configures_native_timeouts(self) -> None:
        source = "http://127.0.0.1/camera"
        with patch("parkview_ml.stream.cv2.VideoCapture") as capture:
            _open(source)
        capture.assert_called_once_with(source, cv2.CAP_FFMPEG, [
            cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, OPEN_TIMEOUT_MS,
            cv2.CAP_PROP_READ_TIMEOUT_MSEC, READ_TIMEOUT_MS,
        ])

    def test_reader_retries_after_read_failure_without_logging_source(self) -> None:
        source = "private-camera-source"
        published = Event()
        frame = np.ones((1, 1, 3), np.uint8)
        broken, recovered, closed = Mock(), Mock(), Mock()
        broken.isOpened.return_value = True
        broken.read.side_effect = RuntimeError(source)
        recovered.isOpened.return_value = True
        closed.isOpened.return_value = False

        recovered_reads = iter(((True, frame),))

        def read_recovered():
            result = next(recovered_reads, None)
            if result is not None:
                return result
            published.set()
            return False, None

        recovered.read.side_effect = read_recovered
        captures = iter((broken, recovered))
        with patch("parkview_ml.stream._open", side_effect=lambda _: next(captures, closed)):
            with self.assertLogs("parkview_ml.stream", level="ERROR") as messages:
                reader = LiveFrameReader(source, reconnect_delay_s=0.01).start()
                try:
                    self.assertTrue(published.wait(timeout=5))
                    latest = reader.latest_frame()
                    self.assertIsNotNone(latest)
                    self.assertEqual(latest.sequence, 1)
                    self.assertEqual(reader.latest_frame().timestamp, latest.timestamp)
                    latest.image.fill(0)
                    np.testing.assert_array_equal(reader.latest(), frame)
                    with patch("parkview_ml.stream.time.monotonic", return_value=latest.received + 11):
                        self.assertIsNone(reader.latest_frame())
                finally:
                    reader.stop()
        broken.release.assert_called_once()
        recovered.release.assert_called_once()
        self.assertNotIn(source, "\n".join(messages.output))

    def test_blocked_capture_shutdown_is_reported_and_release_stays_with_reader(self) -> None:
        reading = Event()
        unblock = Event()
        capture = Mock()
        capture.isOpened.return_value = True

        def blocked_read():
            reading.set()
            unblock.wait(timeout=5)
            return False, None

        capture.read.side_effect = blocked_read
        with patch("parkview_ml.stream._open", return_value=capture):
            reader = LiveFrameReader("private-camera-source").start()
            try:
                self.assertTrue(reading.wait(timeout=5))
                with patch("parkview_ml.stream.CAPTURE_STOP_TIMEOUT_S", 0.01), self.assertLogs(
                    "parkview_ml.stream", level="ERROR",
                ) as messages:
                    reader.stop()
                self.assertIn("did not stop", messages.output[0])
                self.assertNotIn("private-camera-source", messages.output[0])
                capture.release.assert_not_called()
            finally:
                unblock.set()
                reader.stop()
        capture.release.assert_called_once()

    def test_iteration_skips_duplicate_live_frames(self) -> None:
        first = CapturedFrame(np.zeros((1, 1, 3), np.uint8), 1, 100.0, 10.0)
        second = CapturedFrame(np.ones((1, 1, 3), np.uint8), 2, 101.0, 11.0)
        reader = Mock()
        reader.start.return_value = reader
        reader.latest_frame.side_effect = [first, first, first, second, None]
        with (
            patch("parkview_ml.stream.LiveFrameReader", return_value=reader),
            patch("parkview_ml.stream.time.sleep"),
        ):
            frames = iter_frames("http://127.0.0.1/camera")
            try:
                np.testing.assert_array_equal(next(frames), first.image)
                np.testing.assert_array_equal(next(frames), second.image)
                self.assertIsNone(next(frames))
            finally:
                frames.close()
        reader.stop.assert_called_once()

    def test_file_frames_and_grab(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            video = os.path.join(tmp, "v.avi")
            writer = cv2.VideoWriter(video, cv2.VideoWriter_fourcc(*"MJPG"), 10, (64, 48))
            for i in range(50):
                writer.write(np.full((48, 64, 3), i, np.uint8))
            writer.release()
            times = [round(t, 1) for t, _ in iter_file_frames(video, 1.0)]
            self.assertEqual(times, [0.0, 1.0, 2.0, 3.0, 4.0])
            self.assertEqual(grab_one_frame(video).shape, (48, 64, 3))

            image = os.path.join(tmp, "f.png")
            cv2.imwrite(image, np.zeros((20, 30, 3), np.uint8))
            self.assertEqual(grab_one_frame(image).shape, (20, 30, 3))


if __name__ == "__main__":
    unittest.main()
