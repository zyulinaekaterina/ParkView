import hashlib
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from backend.account_api import SESSION_COOKIE
from backend.main import create_app
from backend.occupancy import OccupancyService

API = "/api/v1"
AUTH = f"{API}/auth"
FAVORITES = f"{API}/favorites"
FOREST_LAKE = f"{FAVORITES}/forest-lake"
WRITE_HEADER = {"X-ParkView-Request": "1"}
ACCOUNT = {
    "name": "Анна",
    "email": "anna@example.com",
    "phone": "+7 (900) 000-01-23",
    "city": "Москва",
    "password": "test-password",
}


class AccountApiTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "parkview.sqlite3"

    def client(self, *, write_header=True):
        return TestClient(
            create_app(OccupancyService("off"), db_path=self.path),
            headers=WRITE_HEADER if write_header else {},
        )

    def register(self, client, **fields):
        return client.post(f"{AUTH}/register", json={**ACCOUNT, **fields})

    def login(self, client, login="anna@example.com", password=ACCOUNT["password"]):
        return client.post(f"{AUTH}/login", json={"login": login, "password": password})

    def test_registration_login_and_logout(self):
        with self.client() as client:
            self.assertEqual(client.get(f"{AUTH}/me").status_code, 401)
            response = self.register(client)
            self.assertEqual(response.status_code, 201)
            self.assertEqual(response.headers["cache-control"], "no-store")
            cookie = response.headers["set-cookie"].lower()
            for attribute in ("httponly", "samesite=lax", "path=/api/v1", "max-age=604800"):
                self.assertIn(attribute, cookie)
            user = response.json()
            self.assertEqual(set(user), {"id", "name", "email", "phone", "city"})
            self.assertEqual(client.get(f"{AUTH}/me").json(), user)
            old_token = client.cookies[SESSION_COOKIE]

            self.assertEqual(self.login(client, "wrong@example.com").status_code, 401)
            self.assertEqual(self.login(client, password="wrong-password").status_code, 401)
            self.assertEqual(self.login(client, "79000000123").json(), user)
            new_token = client.cookies[SESSION_COOKIE]
            self.assertNotEqual(new_token, old_token)

            with self.client() as other_browser:
                other_browser.cookies.set(SESSION_COOKIE, old_token, path=API)
                self.assertEqual(other_browser.get(f"{AUTH}/me").status_code, 401)
                other_browser.cookies.set(SESSION_COOKIE, new_token, path=API)
                self.assertEqual(other_browser.get(f"{AUTH}/me").status_code, 200)
                self.assertEqual(client.delete(f"{AUTH}/session").status_code, 204)
                self.assertEqual(other_browser.get(f"{AUTH}/me").status_code, 401)

            self.assertEqual(client.get(f"{AUTH}/me").status_code, 401)
            self.assertEqual(client.delete(f"{AUTH}/session").status_code, 204)
            self.assertEqual(self.login(client, " ANNA@EXAMPLE.COM ").json(), user)

    def test_validation_duplicate_identifiers_and_hashed_storage(self):
        with self.client() as client:
            self.assertEqual(self.register(client).status_code, 201)
            self.assertEqual(self.register(client, email=" ANNA@EXAMPLE.COM ", phone="").status_code, 409)
            self.assertEqual(self.register(client, email="other@example.com", phone="79000000123").status_code, 409)
            response = self.register(client, email="not-an-email", password="do-not-echo-this")
            self.assertEqual(response.status_code, 422)
            self.assertNotIn("do-not-echo-this", response.text)
            response = self.register(client, email="other@example.com", password="secret" * 50)
            self.assertEqual(response.status_code, 422)
            self.assertNotIn("secret", response.text)
            self.assertEqual(self.register(client, email="other@example.com", phone=None).status_code, 422)
            self.assertEqual(self.register(client, email="other@example.com", phone="invalid").status_code, 422)
            self.assertEqual(self.register(client, email="other@example.com", phone="").status_code, 201)
            self.assertEqual(self.register(client, email="third@example.com", phone="").status_code, 201)

            with closing(sqlite3.connect(self.path)) as db:
                hashes = db.execute("SELECT salt, password_hash FROM users").fetchall()
                self.assertEqual(len({salt for salt, _ in hashes}), 3)
                self.assertEqual(len({digest for _, digest in hashes}), 3)
                self.assertTrue(all(ACCOUNT["password"].encode() not in digest for _, digest in hashes))
                token = client.cookies[SESSION_COOKIE].encode()
                digest, = db.execute("SELECT token_hash FROM sessions").fetchone()
                self.assertEqual(digest, hashlib.sha256(token).digest())
                with db:
                    db.execute("UPDATE sessions SET expires_at = 0")
            self.assertEqual(client.get(f"{AUTH}/me").status_code, 401)

    def test_favorites_are_private_and_idempotent(self):
        with self.client() as alice, self.client() as bob:
            self.assertEqual(alice.get(FAVORITES).status_code, 401)
            self.assertEqual(alice.put(FOREST_LAKE).status_code, 401)
            self.assertEqual(alice.delete(FOREST_LAKE).status_code, 401)
            self.assertEqual(self.register(alice).status_code, 201)
            self.assertEqual(self.register(bob, email="bob@example.com", phone="").status_code, 201)

            self.assertEqual(alice.put(f"{FAVORITES}/missing").status_code, 404)
            self.assertEqual(alice.delete(f"{FAVORITES}/missing").status_code, 204)
            self.assertEqual(alice.put(FOREST_LAKE).status_code, 204)
            self.assertEqual(alice.put(FOREST_LAKE).status_code, 204)
            self.assertEqual(bob.get(FAVORITES).json(), [])
            self.assertEqual(bob.delete(FOREST_LAKE).status_code, 204)
            self.assertEqual(alice.get(FAVORITES).json(), ["forest-lake"])

            self.assertEqual(bob.put(FOREST_LAKE).status_code, 204)
            self.assertEqual(alice.delete(FOREST_LAKE).status_code, 204)
            self.assertEqual(alice.delete(FOREST_LAKE).status_code, 204)
            self.assertEqual(alice.get(FAVORITES).json(), [])
            self.assertEqual(bob.get(FAVORITES).json(), ["forest-lake"])

    def test_mutations_require_write_header(self):
        with self.client(write_header=False) as client:
            self.assertEqual(self.register(client).status_code, 403)
            self.assertEqual(client.post(f"{AUTH}/register", json=ACCOUNT, headers=WRITE_HEADER).status_code, 201)
            self.assertEqual(self.login(client).status_code, 403)
            self.assertEqual(client.put(FOREST_LAKE).status_code, 403)
            self.assertEqual(client.delete(FOREST_LAKE).status_code, 403)
            self.assertEqual(client.delete(f"{AUTH}/session").status_code, 403)
            self.assertEqual(client.get(f"{AUTH}/me").status_code, 200)

    def test_accounts_sessions_and_favorites_survive_restart(self):
        with self.client() as client:
            user = self.register(client).json()
            self.assertEqual(client.put(FOREST_LAKE).status_code, 204)
            token = client.cookies[SESSION_COOKIE]

        with self.client() as restarted:
            restarted.cookies.set(SESSION_COOKIE, token, domain="testserver.local", path=API)
            self.assertEqual(restarted.get(f"{AUTH}/me").json(), user)
            self.assertEqual(restarted.get(FAVORITES).json(), ["forest-lake"])
            self.assertEqual(restarted.delete(f"{AUTH}/session").status_code, 204)
            self.assertEqual(self.login(restarted).json(), user)
            self.assertEqual(restarted.get(FAVORITES).json(), ["forest-lake"])
