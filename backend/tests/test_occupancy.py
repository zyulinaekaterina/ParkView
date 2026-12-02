import time
import unittest
from unittest.mock import Mock, patch

import numpy as np

from backend.occupancy import CAMERA_ID, MAX_LIVE_AGE, WORKER_STOP_TIMEOUT_S, OccupancyService
from ml.parkview_ml import FREE, OCCUPIED, OccupancyResult, SpotResult
from ml.parkview_ml.stream import CapturedFrame


class OccupancyWorkerTests(unittest.TestCase):
    def setUp(self):
        self.service = OccupancyService("live", "private-camera-source")
        self.received = time.monotonic() - 0.1
        self.frame = np.zeros((1, 1, 3), np.uint8)

    def captured(self, sequence):
        return CapturedFrame(self.frame, sequence, 1700000000.0 + sequence, self.received)

    @staticmethod
    def result(status):
        return OccupancyResult(CAMERA_ID, 0.0, {"A-1": SpotResult(status)})

    def run_polls(self, frames, results, model_results=None):
        reader = Mock()
        reader.start.return_value = reader
        reader.latest_frame.side_effect = frames
        snapshots = []

        def finish_poll(_delay):
            snapshots.append(self.service.current())
            if len(snapshots) == len(frames):
                self.service._stop.set()
            return self.service._stop.is_set()

        with (
            patch("backend.occupancy.LiveFrameReader", return_value=reader),
            patch("backend.occupancy.load_model", return_value=object(), side_effect=model_results),
            patch("backend.occupancy.detect_occupancy", side_effect=results) as detect,
            patch.object(self.service._stop, "wait", side_effect=finish_poll),
        ):
            self.service._run()
        reader.stop.assert_called_once()
        return snapshots, detect.call_count

    def test_duplicates_do_not_advance_smoothing_or_timestamp(self):
        frames = [self.captured(seq) for seq in (1, 2, 3, 3, 4)]
        results = [self.result(status) for status in (FREE, OCCUPIED, OCCUPIED, OCCUPIED)]
        snapshots, calls = self.run_polls(frames, results)
        self.assertEqual(calls, 4)
        self.assertEqual(
            [snapshot.statuses["A-1"] for snapshot in snapshots],
            [FREE, FREE, FREE, FREE, OCCUPIED],
        )
        self.assertEqual([snapshot.timestamp for snapshot in snapshots], [frame.timestamp for frame in frames])
        self.assertEqual(snapshots[3].received, frames[2].received)

    def test_missing_frame_clears_availability_and_resets_history(self):
        frames = [self.captured(1), self.captured(2), None, self.captured(3)]
        results = [self.result(status) for status in (FREE, OCCUPIED, OCCUPIED)]
        snapshots, _ = self.run_polls(frames, results)
        self.assertIsNone(snapshots[2])
        self.assertEqual(snapshots[3].statuses["A-1"], OCCUPIED)

    def test_worker_recovers_after_model_load_and_inference_failures(self):
        frames = [self.captured(1), self.captured(1), self.captured(2)]
        private_error = RuntimeError("private-camera-source")
        results = [private_error, self.result(FREE)]
        with self.assertLogs("backend.occupancy", level="ERROR") as messages:
            snapshots, calls = self.run_polls(frames, results, [private_error, object(), object()])
        self.assertEqual(calls, 2)
        self.assertEqual(snapshots[:2], [None, None])
        self.assertEqual(snapshots[2].timestamp, frames[2].timestamp)
        self.assertNotIn("private-camera-source", "\n".join(messages.output))

    def test_processing_cannot_publish_a_frame_that_expired_during_inference(self):
        frame = self.captured(1)
        monotonic = Mock(return_value=frame.received + 1)

        def slow_inference():
            monotonic.return_value = frame.received + MAX_LIVE_AGE + 1
            yield self.result(FREE)

        with patch("backend.occupancy.time.monotonic", monotonic):
            snapshots, calls = self.run_polls([frame], slow_inference())
        self.assertEqual(calls, 1)
        self.assertEqual(snapshots, [None])

    def test_shutdown_reports_a_stuck_processing_worker(self):
        thread = Mock()
        thread.is_alive.return_value = True
        self.service._thread = thread
        with self.assertLogs("backend.occupancy", level="ERROR") as messages:
            self.service.stop()
        thread.join.assert_called_once_with(timeout=WORKER_STOP_TIMEOUT_S)
        self.assertIn("did not stop", messages.output[0])
