import hashlib
import logging
import secrets
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Literal

from pydantic import EmailStr, TypeAdapter, ValidationError

from .schema import LoginRequest, RegisterRequest, User, phone_key

SESSION_TTL = 7 * 24 * 60 * 60
SQLITE_BUSY_TIMEOUT = 2.0
SCHEMA_VERSION = 1
EMAIL_ADDRESS = TypeAdapter(EmailStr)
logger = logging.getLogger(__name__)


class SessionRequired(Exception):
    pass


class SessionChanged(Exception):
    pass


def password_hash(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(
        password.encode(), salt=salt, n=2**15, r=8, p=3, maxmem=64 * 1024**2
    )


def token_hash(token: str | None) -> bytes | None:
    return hashlib.sha256(token.encode()).digest() if token else None


def normalized_login_email(value: str) -> str:
    try:
        return EMAIL_ADDRESS.validate_python(value).lower()
    except ValidationError:
        # Older accounts can still sign in with the address accepted at registration.
        return value.lower()


class Accounts:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def connection(self, transaction: Literal["DEFERRED", "IMMEDIATE"] | None = None):
        with closing(sqlite3.connect(self.path, timeout=SQLITE_BUSY_TIMEOUT)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            with db:
                if transaction is not None:
                    db.execute(f"BEGIN {transaction}")
                yield db

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection("IMMEDIATE") as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == SCHEMA_VERSION:
                return
            if version != 0:
                raise RuntimeError(f"Unsupported ParkView database version: {version}")
            db.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY NOT NULL,
                    name TEXT NOT NULL,
                    email TEXT NOT NULL UNIQUE,
                    phone TEXT NOT NULL,
                    phone_key TEXT UNIQUE,
                    city TEXT NOT NULL,
                    salt BLOB NOT NULL,
                    password_hash BLOB NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash BLOB PRIMARY KEY NOT NULL,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    expires_at INTEGER NOT NULL
                )
            """)
            db.execute("ALTER TABLE sessions ADD COLUMN revoked INTEGER NOT NULL DEFAULT 0")
            db.execute("CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions(expires_at)")
            db.execute("""
                CREATE TABLE IF NOT EXISTS favorites (
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    parking_id TEXT NOT NULL,
                    PRIMARY KEY (user_id, parking_id)
                )
            """)
            db.execute("CREATE TABLE phone_conflicts (phone_key TEXT PRIMARY KEY NOT NULL)")
            conflicts = self.migrate_phone_keys(db)
            db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        if conflicts:
            logger.warning(
                "Phone login disabled for %d ambiguous legacy numbers; affected accounts use email",
                conflicts,
            )

    @staticmethod
    def migrate_phone_keys(db: sqlite3.Connection) -> int:
        owners: dict[str, list[str]] = {}
        for row in db.execute("SELECT id, phone FROM users WHERE phone != ''"):
            key = phone_key(row["phone"])
            if key is not None:
                owners.setdefault(key, []).append(row["id"])
        # Decide ownership before rewriting any keys. A shared key is reserved, never reassigned.
        conflicts = [key for key, ids in owners.items() if len(ids) > 1]
        db.execute("UPDATE users SET phone_key = NULL WHERE phone_key IS NOT NULL")
        db.executemany(
            "UPDATE users SET phone_key = ? WHERE id = ?",
            ((key, ids[0]) for key, ids in owners.items() if len(ids) == 1),
        )
        db.executemany("INSERT INTO phone_conflicts VALUES (?)", ((key,) for key in conflicts))
        return len(conflicts)

    def register(self, data: RegisterRequest, previous: str | None) -> tuple[User, str] | None:
        user = User(
            id=str(uuid.uuid4()), name=data.name, email=data.email.lower(),
            phone=data.phone, city=data.city,
        )
        salt = secrets.token_bytes(16)
        digest = password_hash(data.password.get_secret_value(), salt)
        key = phone_key(user.phone)
        with self.connection("IMMEDIATE") as db:
            if db.execute("SELECT 1 FROM phone_conflicts WHERE phone_key = ?", (key,)).fetchone():
                return None
            result = db.execute(
                """
                INSERT INTO users (id, name, email, phone, phone_key, city, salt, password_hash)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING
                """,
                (user.id, user.name, user.email, user.phone, key, user.city, salt, digest),
            )
            if not result.rowcount:
                return None
            token = self.create_session(db, user.id, previous)
        return user, token

    def login(self, data: LoginRequest, previous: str | None) -> tuple[User, str] | None:
        exact_email = data.login.lower()
        email = normalized_login_email(data.login) if "@" in data.login else exact_email
        with self.connection() as db:
            row = db.execute(
                """
                SELECT * FROM users WHERE email IN (?, ?) OR phone_key = ?
                ORDER BY email = ? DESC LIMIT 1
                """,
                (exact_email, email, phone_key(data.login), exact_email),
            ).fetchone()
        salt = row["salt"] if row else bytes(16)
        expected = row["password_hash"] if row else bytes(64)
        digest = password_hash(data.password.get_secret_value(), salt)
        if not secrets.compare_digest(digest, expected) or row is None:
            return None
        user = User.model_validate(dict(row))
        with self.connection("IMMEDIATE") as db:
            token = self.create_session(db, user.id, previous)
        return user, token

    def create_session(self, db: sqlite3.Connection, user_id: str, previous: str | None) -> str:
        now = int(time.time())
        db.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
        self.revoke_session(db, previous)
        token = secrets.token_urlsafe(32)
        db.execute(
            "INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
            (token_hash(token), user_id, now + SESSION_TTL),
        )
        return token

    @staticmethod
    def active_or_revoked_session(db: sqlite3.Connection, digest: bytes | None) -> sqlite3.Row | None:
        return db.execute(
            "SELECT user_id, revoked FROM sessions WHERE token_hash = ? AND expires_at > ?",
            (digest, int(time.time())),
        ).fetchone()

    def revoke_session(
        self, db: sqlite3.Connection, token: str | None, expected_user: str | None = None,
    ) -> bool:
        if not token:
            return False
        digest = token_hash(token)
        row = self.active_or_revoked_session(db, digest)
        if row is None:
            return False
        if row["revoked"] or (expected_user is not None and row["user_id"] != expected_user):
            raise SessionChanged
        # Keep a marker until expiry so a repeated rotation cannot issue another token.
        db.execute("UPDATE sessions SET revoked = 1 WHERE token_hash = ?", (digest,))
        return True

    def user_for_session(self, token: str | None) -> User | None:
        if not token:
            return None
        with self.connection() as db:
            row = db.execute(
                """
                SELECT users.id, users.name, users.email, users.phone, users.city
                FROM sessions JOIN users ON sessions.user_id = users.id
                WHERE sessions.token_hash = ? AND sessions.expires_at > ? AND sessions.revoked = 0
                """,
                (token_hash(token), int(time.time())),
            ).fetchone()
        return User.model_validate(dict(row)) if row else None

    def logout(self, token: str | None, expected_user: str | None) -> bool:
        if not token:
            return False
        with self.connection("IMMEDIATE") as db:
            return self.revoke_session(db, token, expected_user)

    @contextmanager
    def favorite_access(self, token: str | None, expected_user: str, *, write: bool = False):
        if not token:
            raise SessionRequired
        # Check the session and perform the operation in the same SQLite transaction.
        with self.connection("IMMEDIATE" if write else "DEFERRED") as db:
            row = self.active_or_revoked_session(db, token_hash(token))
            if row is None or row["revoked"]:
                raise SessionRequired
            if row["user_id"] != expected_user:
                raise SessionChanged
            yield db, row["user_id"]

    @staticmethod
    def favorites(db: sqlite3.Connection, user_id: str) -> list[str]:
        rows = db.execute(
            "SELECT parking_id FROM favorites WHERE user_id = ? ORDER BY parking_id",
            (user_id,),
        ).fetchall()
        return [row["parking_id"] for row in rows]

    @staticmethod
    def add_favorite(db: sqlite3.Connection, user_id: str, parking_id: str) -> None:
        db.execute(
            "INSERT INTO favorites (user_id, parking_id) VALUES (?, ?) ON CONFLICT DO NOTHING",
            (user_id, parking_id),
        )

    @staticmethod
    def remove_favorite(db: sqlite3.Connection, user_id: str, parking_id: str) -> None:
        db.execute(
            "DELETE FROM favorites WHERE user_id = ? AND parking_id = ?", (user_id, parking_id)
        )
