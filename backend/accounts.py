import hashlib
import secrets
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

from .schema import LoginRequest, RegisterRequest, User, phone_key

SESSION_TTL = 7 * 24 * 60 * 60


def password_hash(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(
        password.encode(), salt=salt, n=2**15, r=8, p=3, maxmem=64 * 1024**2
    )


def token_hash(token: str | None) -> bytes | None:
    return hashlib.sha256(token.encode()).digest() if token else None


class Accounts:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            with db:
                yield db

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.executescript("""
                BEGIN;
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY NOT NULL,
                    name TEXT NOT NULL,
                    email TEXT NOT NULL UNIQUE,
                    phone TEXT NOT NULL,
                    phone_key TEXT UNIQUE,
                    city TEXT NOT NULL,
                    salt BLOB NOT NULL,
                    password_hash BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash BLOB PRIMARY KEY NOT NULL,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    expires_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions(expires_at);
                CREATE TABLE IF NOT EXISTS favorites (
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    parking_id TEXT NOT NULL,
                    PRIMARY KEY (user_id, parking_id)
                );
                COMMIT;
            """)

    def register(self, data: RegisterRequest, previous: str | None) -> tuple[User, str] | None:
        user = User(
            id=str(uuid.uuid4()), name=data.name, email=data.email.lower(),
            phone=data.phone, city=data.city,
        )
        salt = secrets.token_bytes(16)
        digest = password_hash(data.password.get_secret_value(), salt)
        with self.connection() as db:
            result = db.execute(
                """
                INSERT INTO users (id, name, email, phone, phone_key, city, salt, password_hash)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING
                """,
                (user.id, user.name, user.email, user.phone, phone_key(user.phone), user.city, salt, digest),
            )
            if not result.rowcount:
                return None
            token = self.create_session(db, user.id, previous)
        return user, token

    def login(self, data: LoginRequest, previous: str | None) -> tuple[User, str] | None:
        with self.connection() as db:
            row = db.execute(
                "SELECT * FROM users WHERE email = ? OR phone_key = ?",
                (data.login.lower(), phone_key(data.login)),
            ).fetchone()
        salt = row["salt"] if row else bytes(16)
        expected = row["password_hash"] if row else bytes(64)
        digest = password_hash(data.password.get_secret_value(), salt)
        if not secrets.compare_digest(digest, expected) or row is None:
            return None
        user = User.model_validate(dict(row))
        with self.connection() as db:
            token = self.create_session(db, user.id, previous)
        return user, token

    @staticmethod
    def create_session(db: sqlite3.Connection, user_id: str, previous: str | None) -> str:
        now = int(time.time())
        token = secrets.token_urlsafe(32)
        db.execute(
            "DELETE FROM sessions WHERE expires_at <= ? OR token_hash = ?",
            (now, token_hash(previous)),
        )
        db.execute(
            "INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
            (token_hash(token), user_id, now + SESSION_TTL),
        )
        return token

    def user_for_session(self, token: str | None) -> User | None:
        if not token:
            return None
        with self.connection() as db:
            row = db.execute(
                """
                SELECT users.id, users.name, users.email, users.phone, users.city
                FROM sessions JOIN users ON sessions.user_id = users.id
                WHERE sessions.token_hash = ? AND sessions.expires_at > ?
                """,
                (token_hash(token), int(time.time())),
            ).fetchone()
        return User.model_validate(dict(row)) if row else None

    def logout(self, token: str | None) -> None:
        if token:
            with self.connection() as db:
                db.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash(token),))

    def favorites(self, user_id: str) -> list[str]:
        with self.connection() as db:
            rows = db.execute(
                "SELECT parking_id FROM favorites WHERE user_id = ? ORDER BY parking_id",
                (user_id,),
            ).fetchall()
        return [row["parking_id"] for row in rows]

    def add_favorite(self, user_id: str, parking_id: str) -> None:
        with self.connection() as db:
            db.execute(
                "INSERT INTO favorites (user_id, parking_id) VALUES (?, ?) ON CONFLICT DO NOTHING",
                (user_id, parking_id),
            )

    def remove_favorite(self, user_id: str, parking_id: str) -> None:
        with self.connection() as db:
            db.execute(
                "DELETE FROM favorites WHERE user_id = ? AND parking_id = ?", (user_id, parking_id)
            )
