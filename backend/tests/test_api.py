import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from backend.main import create_app
from backend.occupancy import MAX_LIVE_AGE, OccupancyService, Snapshot


class ApiTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.db_path = Path(directory) / "parkview.sqlite3"

    def test_real_model_on_demo_fixture(self):
        with TestClient(create_app(OccupancyService("demo"), db_path=self.db_path)) as client:
            response = client.get("/api/v1/parkings/forest-lake")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["cache-control"], "no-store")
            parking = response.json()
            self.assertEqual(parking["availability"], "demo")
            self.assertEqual(parking["occupancy"], {"free": 11, "total": 14})
            occupied = {
                spot["id"] for row in parking["rows"] for spot in row if spot["status"] == "occupied"
            }
            self.assertEqual(occupied, {"A-8", "A-11", "B-1"})
            self.assertFalse(parking["cameras"][0]["online"])
            self.assertIsNotNone(parking["updatedAt"])
            self.assertEqual(
                client.get("/api/v1/health").json(),
                {"status": "ok", "mode": "demo", "dataAvailable": True},
            )

    def test_no_camera_data_is_not_reported_as_occupied(self):
        with TestClient(create_app(OccupancyService("off"), db_path=self.db_path)) as client:
            response = client.get("/api/v1/parkings")
            self.assertEqual(response.status_code, 200)
            parkings = response.json()
            self.assertIn("forest-lake", {parking["id"] for parking in parkings})
            for parking in parkings:
                self.assertEqual(parking["availability"], "unavailable")
                self.assertIsNone(parking["updatedAt"])
                self.assertEqual(
                    {spot["status"] for row in parking["rows"] for spot in row},
                    {"uncovered"},
                )
            self.assertEqual(client.get("/api/v1/parkings/not-a-parking").status_code, 404)
            self.assertEqual(client.get("/api/v1/missing").status_code, 404)
            self.assertFalse(client.get("/api/v1/health").json()["dataAvailable"])

    def test_live_snapshot_expires(self):
        service = OccupancyService("live", "unused-in-this-test")
        service._snapshot = Snapshot({"A-1": "free"}, time.time(), time.monotonic())
        self.assertIsNotNone(service.current())
        service._snapshot = Snapshot({"A-1": "free"}, time.time(), time.monotonic() - MAX_LIVE_AGE - 1)
        self.assertIsNone(service.current())

    def test_openapi_publishes_health_and_required_nullable_parking_timestamp(self):
        with TestClient(create_app(OccupancyService("off"), db_path=self.db_path)) as client:
            response = client.get("/api/v1/health")
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(response.json(), {"status": "ok", "mode": "off", "dataAvailable": False})
            schema = client.get("/openapi.json").json()
        paths = schema["paths"]
        health = paths["/api/v1/health"]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
        self.assertEqual(health, {"$ref": "#/components/schemas/Health"})
        detail = paths["/api/v1/parkings/{parking_id}"]["get"]["responses"]["404"]
        self.assertEqual(detail["content"]["application/json"]["schema"], {"$ref": "#/components/schemas/AccountError"})
        parking = schema["components"]["schemas"]["Parking"]
        self.assertIn("updatedAt", parking["required"])
        self.assertEqual({entry["type"] for entry in parking["properties"]["updatedAt"]["anyOf"]}, {"number", "null"})


if __name__ == "__main__":
    unittest.main()
