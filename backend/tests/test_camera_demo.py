import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import cv2
import numpy as np
from fastapi.testclient import TestClient

from backend.main import create_app
from backend.occupancy import ML, OccupancyService
from ml.parkview_ml import Detection, load_zones
from scripts import camera_demo


class CameraDemoTests(unittest.TestCase):
    def test_same_frame_for_report_and_api(self):
        class Detector:
            def detect(self, frame):
                return [Detection(142, 127, 229, 149, 0.87, 'car')]

        directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(camera_demo, 'CACHE', directory))
        areas = []
        for camera in camera_demo.CAMERAS:
            zones = load_zones(ML / 'zones' / f'{camera.id}.json')
            width, height = zones.frame_size
            image = np.zeros((height, width, 3), dtype=np.uint8)
            (directory / f'{camera.id}.jpg').write_bytes(cv2.imencode('.jpg', image)[1].tobytes())
            area, report = camera_demo.analyze(camera, Detector(), False)
            self.assertEqual(set(report['scores']), set(zones.spot_ids))
            areas.append((area, report))
        service = OccupancyService('demo')
        forest = camera_demo.forest_report(service, Detector())
        self.assertEqual(len(forest['spots']), 15)
        self.assertEqual(forest['parking_id'], 'forest-lake')
        app = create_app(service, db_path=directory / 'db',
                         demo_areas=[entry for entry, _ in areas])
        with TestClient(app) as client:
            for report in [forest, *(report for _, report in areas)]:
                parking = client.get('/api/v1/parkings/' + report['parking_id']).json()
                self.assertEqual(parking['availability'], 'demo')
                self.assertFalse(parking['cameras'][0]['online'])
                if report['url']:
                    self.assertNotIn(report['url'], str(parking))
                self.assertEqual({s['id']: s['status'] for row in parking['rows'] for s in row},
                                 {key: item['status'] for key, item in report['scores'].items()})
                if report['camera_id'] == 'ca-park-ride-west':
                    self.assertEqual(report['scores']['W-3']['status'], 'occupied')
