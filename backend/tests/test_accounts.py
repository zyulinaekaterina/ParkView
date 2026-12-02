import hashlib
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.account_api import EXPECTED_USER_HEADER, SESSION_COOKIE
from backend.accounts import Accounts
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

    def show_user(self, client, user):
        client.headers[EXPECTED_USER_HEADER] = user["id"]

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
            self.assertEqual(self.login(client, "8 (900) 000-01-23").json(), user)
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
            self.assertEqual(self.login(client, "900 000-01-23").json(), user)

    def test_validation_duplicate_identifiers_and_hashed_storage(self):
        with self.client() as client:
            self.assertEqual(self.register(client).status_code, 201)
            self.assertEqual(self.register(client, email=" ANNA@EXAMPLE.COM ", phone="").status_code, 409)
            self.assertEqual(
                self.register(client, email="other@example.com", phone="8 (900) 000-01-23").status_code,
                409,
            )
            response = self.register(client, email="person@example..com", password="do-not-echo-this")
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
                digest, = db.execute("SELECT token_hash FROM sessions WHERE revoked = 0").fetchone()
                self.assertEqual(digest, hashlib.sha256(token).digest())
                with db:
                    db.execute("UPDATE sessions SET expires_at = 0")
            self.assertEqual(client.get(f"{AUTH}/me").status_code, 401)

    def test_favorites_are_private_and_idempotent(self):
        with self.client() as alice, self.client() as bob:
            self.assertEqual(alice.get(FAVORITES).status_code, 401)
            self.assertEqual(alice.put(FOREST_LAKE).status_code, 401)
            self.assertEqual(alice.delete(FOREST_LAKE).status_code, 401)
            alice_user = self.register(alice).json()
            bob_user = self.register(bob, email="bob@example.com", phone="").json()
            self.assertEqual(alice.get(FAVORITES).status_code, 422)
            self.show_user(alice, alice_user)
            self.show_user(bob, bob_user)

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

    def test_stale_account_cannot_use_another_accounts_cookie(self):
        with self.client() as browser:
            alice = self.register(browser).json()
            self.show_user(browser, alice)
            self.assertEqual(browser.put(FOREST_LAKE).status_code, 204)

            bob = self.register(browser, email="bob@example.com", phone="").json()
            self.assertEqual(browser.get(f"{AUTH}/me").json(), bob)
            self.assertEqual(browser.get(FAVORITES).status_code, 409)
            self.assertEqual(browser.put(FOREST_LAKE).status_code, 409)
            self.assertEqual(browser.delete(FOREST_LAKE).status_code, 409)
            self.assertEqual(browser.delete(f"{AUTH}/session").status_code, 409)
            self.show_user(browser, bob)
            self.assertEqual(browser.get(FAVORITES).json(), [])
            self.assertEqual(self.login(browser).json(), alice)
            self.show_user(browser, alice)
            self.assertEqual(browser.get(FAVORITES).json(), ["forest-lake"])

    def test_mutations_require_write_header(self):
        with self.client(write_header=False) as client:
            self.assertEqual(self.register(client).status_code, 403)
            response = client.post(f"{AUTH}/register", json=ACCOUNT, headers=WRITE_HEADER)
            self.assertEqual(response.status_code, 201)
            self.show_user(client, response.json())
            self.assertEqual(self.login(client).status_code, 403)
            self.assertEqual(client.put(FOREST_LAKE).status_code, 403)
            self.assertEqual(client.put(FOREST_LAKE, headers={"X-ParkView-Request": "0"}).status_code, 403)
            self.assertEqual(client.delete(FOREST_LAKE).status_code, 403)
            self.assertEqual(client.delete(f"{AUTH}/session").status_code, 403)
            self.assertEqual(client.get(f"{AUTH}/me").status_code, 200)

    def test_accounts_sessions_and_favorites_survive_restart(self):
        with self.client() as client:
            user = self.register(client).json()
            self.show_user(client, user)
            self.assertEqual(client.put(FOREST_LAKE).status_code, 204)
            token = client.cookies[SESSION_COOKIE]

        with self.client() as restarted:
            restarted.cookies.set(SESSION_COOKIE, token, domain="testserver.local", path=API)
            self.show_user(restarted, user)
            self.assertEqual(restarted.get(f"{AUTH}/me").json(), user)
            self.assertEqual(restarted.get(FAVORITES).json(), ["forest-lake"])
            self.assertEqual(restarted.delete(f"{AUTH}/session").status_code, 204)
            self.assertEqual(self.login(restarted).json(), user)
            self.assertEqual(restarted.get(FAVORITES).json(), ["forest-lake"])

    def test_only_one_parallel_rotation_can_succeed(self):
        with self.client() as first, self.client() as second, ThreadPoolExecutor(2) as pool:
            self.assertEqual(self.register(first).status_code, 201)
            original = first.cookies[SESSION_COOKIE]
            second.cookies.set(SESSION_COOKIE, original, domain="testserver.local", path=API)
            requests = [(client, pool.submit(self.login, client)) for client in (first, second)]
            results = [(client, job.result(timeout=10)) for client, job in requests]
            self.assertEqual(sorted(response.status_code for _, response in results), [200, 409])
            winner = next(client for client, response in results if response.status_code == 200)
            loser, rejected = next((client, response) for client, response in results if response.status_code == 409)
            self.assertNotIn("set-cookie", rejected.headers)
            self.assertEqual(loser.get(f"{AUTH}/me").status_code, 401)
            self.assertEqual(self.login(loser).status_code, 409)
            self.assertEqual(loser.delete(f"{AUTH}/session").status_code, 409)
            self.assertEqual(winner.get(f"{AUTH}/me").status_code, 200)
            self.assertEqual(winner.delete(f"{AUTH}/session").status_code, 204)
            with closing(sqlite3.connect(self.path)) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM sessions WHERE revoked = 0").fetchone()[0], 0)
            loser.cookies.clear()
            self.assertEqual(self.login(loser).status_code, 200)

    def test_favorite_waiting_to_write_cannot_outlive_logout(self):
        reached_access = Event()
        allow_access = Event()
        favorite_access = Accounts.favorite_access

        @contextmanager
        def delayed_access(store, *args, **kwargs):
            reached_access.set()
            if not allow_access.wait(timeout=5):
                raise TimeoutError("Test did not release the favorite request")
            with favorite_access(store, *args, **kwargs) as access:
                yield access

        with self.client() as browser, self.client() as delayed, ThreadPoolExecutor(1) as pool:
            user = self.register(browser).json()
            delayed.cookies.set(SESSION_COOKIE, browser.cookies[SESSION_COOKIE], path=API)
            self.show_user(delayed, user)
            with patch.object(Accounts, "favorite_access", delayed_access):
                pending = pool.submit(delayed.put, FOREST_LAKE)
                try:
                    self.assertTrue(reached_access.wait(timeout=5))
                    self.assertEqual(browser.delete(f"{AUTH}/session").status_code, 204)
                finally:
                    allow_access.set()
                self.assertEqual(pending.result(timeout=5).status_code, 401)
            self.assertEqual(self.login(browser).status_code, 200)
            self.show_user(browser, user)
            self.assertEqual(browser.get(FAVORITES).json(), [])

    def test_locked_database_returns_retryable_json(self):
        with self.client() as client, closing(sqlite3.connect(self.path)) as lock:
            self.show_user(client, self.register(client).json())
            with lock, patch("backend.accounts.SQLITE_BUSY_TIMEOUT", 0.05):
                lock.execute("BEGIN IMMEDIATE")
                response = client.put(FOREST_LAKE)
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.headers["retry-after"], "1")
                self.assertIsInstance(response.json()["detail"], str)
                self.assertEqual(client.get(FAVORITES).json(), [])
            self.assertEqual(client.put(FOREST_LAKE).status_code, 204)
            self.assertEqual(client.get(FAVORITES).json(), ["forest-lake"])

    def test_migration_reserves_conflicting_phones_and_preserves_accounts(self):
        with self.client() as client:
            alice = self.register(client, email="alice@example.com").json()
            self.show_user(client, alice)
            self.assertEqual(client.put(FOREST_LAKE).status_code, 204)
            bob = self.register(client, email="bob@example.com", phone="").json()
            carol = self.register(client, email="carol@example.com", phone="8 (901) 123-45-67").json()
            current_session = client.cookies[SESSION_COOKIE]

        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("ALTER TABLE sessions DROP COLUMN revoked")
            db.execute("DROP TABLE phone_conflicts")
            db.execute("PRAGMA user_version = 0")
            db.execute(
                "UPDATE users SET phone = ?, phone_key = ? WHERE id = ?",
                ("8 (900) 000-01-23", "89000000123", bob["id"]),
            )
            db.execute("UPDATE users SET phone_key = '89011234567' WHERE id = ?", (carol["id"],))

        with self.assertLogs("backend.accounts", level="WARNING") as messages, self.client() as client:
            self.assertNotIn("89000000123", "\n".join(messages.output))
            client.cookies.set(SESSION_COOKIE, current_session, domain="testserver.local", path=API)
            self.assertEqual(client.get(f"{AUTH}/me").json(), carol)
            self.assertEqual(self.login(client, "+7 901 123-45-67").json(), carol)
            self.assertEqual(self.login(client, "8 (900) 000-01-23").status_code, 401)
            self.assertEqual(self.login(client, "+7 900 000-01-23").status_code, 401)
            migration_duplicate = self.register(client, email="new@example.com", phone="9000000123")
            self.assertEqual(migration_duplicate.status_code, 409)
            self.assertEqual(self.login(client, "bob@example.com").json()["id"], bob["id"])
            self.assertEqual(self.login(client, "alice@example.com").json(), alice)
            self.show_user(client, alice)
            self.assertEqual(client.get(FAVORITES).json(), ["forest-lake"])

        with self.client() as reopened:
            self.assertEqual(self.login(reopened, "9011234567").json(), carol)

    def test_openapi_documents_cookies_headers_and_errors(self):
        with self.client() as client:
            schema = client.get("/openapi.json").json()
        paths = schema["paths"]
        session_scheme = schema["components"]["securitySchemes"]["ParkViewSession"]
        self.assertEqual((session_scheme["in"], session_scheme["name"]), ("cookie", SESSION_COOKIE))
        account_operations = {
            (f"{AUTH}/register", "post"): (403, 409, 422, 503),
            (f"{AUTH}/login", "post"): (401, 403, 409, 422, 503),
            (f"{AUTH}/me", "get"): (401, 503),
            (f"{AUTH}/session", "delete"): (403, 409, 422, 503),
            (FAVORITES, "get"): (401, 409, 422, 503),
            (f"{FAVORITES}/{{parking_id}}", "put"): (401, 403, 404, 409, 422, 503),
            (f"{FAVORITES}/{{parking_id}}", "delete"): (401, 403, 409, 422, 503),
        }
        for (path, method), statuses in account_operations.items():
            with self.subTest(path=path, method=method):
                operation = paths[path][method]
                headers = {
                    item["name"].lower(): item for item in operation.get("parameters", [])
                    if item["in"] == "header"
                }
                if method != "get":
                    self.assertTrue(headers["x-parkview-request"]["required"])
                if path.startswith(FAVORITES):
                    self.assertTrue(headers[EXPECTED_USER_HEADER.lower()]["required"])
                if path.startswith(FAVORITES) or path == f"{AUTH}/me":
                    self.assertIn({"ParkViewSession": []}, operation["security"])
                for status in statuses:
                    error = operation["responses"][str(status)]["content"]["application/json"]["schema"]
                    self.assertEqual(error, {"$ref": "#/components/schemas/AccountError"})
        for action, method, status in (("register", "post", "201"), ("login", "post", "200"),
                                       ("session", "delete", "204")):
            self.assertIn("Set-Cookie", paths[f"{AUTH}/{action}"][method]["responses"][status]["headers"])
