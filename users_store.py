"""Multi-user authentication, per-user OKX credentials, and tenant workspace store in SQLite."""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
from typing import Iterator
from dataclasses import dataclass
from datetime import datetime
from datetime import timezone
from pathlib import Path
from typing import Any

from fills_db import DEFAULT_FILLS_DB_PATH
from fills_db import FillsDB
from pods_store import DEFAULT_PODS_PATH
from pods_store import DEFAULT_STATE_DIR
from pods_store import PodPortfolioConfig
from pods_store import save_pods_config

_USERNAME_RE = re.compile(r"^[a-zA-Z0-9_-]{3,32}$")
_PBKDF2_ALGO = "pbkdf2_sha256"
_PBKDF2_ITERS = 260_000


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _mask_secret(val: str) -> str:
    clean = (val or "").strip()
    if not clean:
        return ""
    if len(clean) <= 8:
        return "*" * len(clean)
    return f"{clean[:4]}****{clean[-4:]}"


_COIN_SEP_RE = re.compile(r"[\s,;，；、]+")
_SKIP_SETTLE_COINS = frozenset({"USDT", "USDC", "USD"})


def normalize_allowed_coins(raw: str | list[str] | None) -> list[str]:
    """Normalize user-specified API key coin whitelist, dropping quote/settlement coins."""
    if raw is None:
        return []
    tokens = raw if isinstance(raw, list) else _COIN_SEP_RE.split(str(raw))
    out: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        s = str(tok or "").strip().upper()
        if not s:
            continue
        if s.endswith("-USDT-SWAP"):
            s = s[:-10]
        elif s.endswith("-USDT"):
            s = s[:-5]
        if not s or s in _SKIP_SETTLE_COINS or s in seen:
            continue
        seen.add(s)
        out.append(s)
    return out


def hash_password(password: str) -> str:
    """Hash a plaintext password using PBKDF2-HMAC-SHA256 with a random 16-byte salt."""
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _PBKDF2_ITERS)
    return f"{_PBKDF2_ALGO}${_PBKDF2_ITERS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a plaintext password against a stored PBKDF2-HMAC-SHA256 hash."""
    if not password or not stored_hash:
        return False
    parts = stored_hash.split("$")
    if len(parts) != 4:
        return False
    algo, iters_s, salt_hex, expected_hex = parts
    if algo != _PBKDF2_ALGO:
        return False
    try:
        iters = int(iters_s)
        salt = bytes.fromhex(salt_hex)
    except ValueError:
        return False
    if iters < 10_000 or not salt:
        return False
    computed_hex = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iters).hex()
    return hmac.compare_digest(computed_hex, expected_hex)


@dataclass
class UserRecord:
    """Public/internal representation of an application user."""

    id: int
    username: str
    display_name: str
    role: str
    is_active: bool
    is_legacy_owner: bool
    created_at: str
    updated_at: str
    last_login_at: str | None = None

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "id": int(self.id),
            "username": self.username,
            "display_name": self.display_name or self.username,
            "role": self.role,
            "is_active": bool(self.is_active),
            "is_legacy_owner": bool(self.is_legacy_owner),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "last_login_at": self.last_login_at,
        }


@dataclass(frozen=True)
class TenantWorkspace:
    """Isolated filesystem paths for a user's pods, state ledgers, logs, and backtest output."""

    user_id: int
    is_legacy_owner: bool
    pods_path: Path
    state_dir: Path
    logs_dir: Path
    runtime_procs_path: Path
    output_dir: Path
    fills_db_path: Path


def _row_to_user(row: sqlite3.Row) -> UserRecord:
    return UserRecord(
        id=int(row["id"]),
        username=str(row["username"]),
        display_name=str(row["display_name"] or ""),
        role=str(row["role"] or "user"),
        is_active=bool(row["is_active"]),
        is_legacy_owner=bool(row["is_legacy_owner"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        last_login_at=str(row["last_login_at"]) if row["last_login_at"] else None,
    )


class UsersDB:
    """Thread- and multi-process-safe SQLite store (WAL mode) for users and per-user OKX credentials."""

    def __init__(self, db_path: Path = DEFAULT_FILLS_DB_PATH) -> None:
        self.db_path = Path(db_path)

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    @contextmanager
    def _session(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
            if conn.in_transaction:
                conn.commit()
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise
        finally:
            conn.close()

    def init_db(self) -> None:
        """Create users, user_credentials, and app_meta tables if they do not exist."""
        with self._session() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    display_name TEXT NOT NULL DEFAULT '',
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'user',
                    is_active INTEGER NOT NULL DEFAULT 1,
                    is_legacy_owner INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_login_at TEXT
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS user_credentials (
                    user_id INTEGER PRIMARY KEY,
                    api_key TEXT NOT NULL DEFAULT '',
                    api_secret TEXT NOT NULL DEFAULT '',
                    api_passphrase TEXT NOT NULL DEFAULT '',
                    proxy_url TEXT NOT NULL DEFAULT '',
                    allowed_coins TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
                );
                """
            )
            cred_cols = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(user_credentials);").fetchall()
            }
            if "allowed_coins" not in cred_cols:
                conn.execute(
                    "ALTER TABLE user_credentials ADD COLUMN allowed_coins TEXT NOT NULL DEFAULT '';"
                )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS app_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            conn.commit()

    @staticmethod
    def validate_username(username: str) -> str:
        clean = (username or "").strip()
        if not _USERNAME_RE.match(clean):
            raise ValueError("用户名需为 3~32 位字母、数字、下划线或短横线")
        return clean

    @staticmethod
    def validate_password(password: str) -> None:
        if not password or len(password) < 6 or len(password) > 128:
            raise ValueError("密码长度需在 6~128 个字符之间")

    def get_or_create_session_secret(self, env_secret: str = "") -> str:
        """Return explicit env secret or a persistent random secret stored in app_meta."""
        clean_env = (env_secret or "").strip()
        if clean_env:
            return clean_env
        self.init_db()
        with self._session() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            row = conn.execute("SELECT value FROM app_meta WHERE key = 'session_secret';").fetchone()
            if row and str(row["value"]).strip():
                conn.commit()
                return str(row["value"]).strip()
            generated = secrets.token_hex(32)
            conn.execute(
                "INSERT INTO app_meta (key, value) VALUES ('session_secret', ?);",
                (generated,),
            )
            conn.commit()
            return generated

    def has_any_users(self) -> bool:
        self.init_db()
        with self._session() as conn:
            row = conn.execute("SELECT 1 FROM users LIMIT 1;").fetchone()
            return row is not None

    def _import_env_credentials_unlocked(
        self,
        conn: sqlite3.Connection,
        user_id: int,
        env_data: dict[str, str],
        now_iso: str,
    ) -> None:
        api_key = (env_data.get("OKX_DEMO_API_KEY") or os.getenv("OKX_DEMO_API_KEY") or os.getenv("OKX_API_KEY") or "").strip()
        api_secret = (env_data.get("OKX_DEMO_API_SECRET") or os.getenv("OKX_DEMO_API_SECRET") or os.getenv("OKX_API_SECRET") or "").strip()
        api_passphrase = (
            env_data.get("OKX_DEMO_API_PASSPHRASE")
            or os.getenv("OKX_DEMO_API_PASSPHRASE")
            or os.getenv("OKX_API_PASSPHRASE")
            or ""
        ).strip()
        proxy_url = (env_data.get("OKX_PROXY_URL") or os.getenv("OKX_PROXY_URL") or "").strip()
        if api_key or api_secret or api_passphrase or proxy_url:
            conn.execute(
                """
                INSERT INTO user_credentials (user_id, api_key, api_secret, api_passphrase, proxy_url, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    api_key = excluded.api_key,
                    api_secret = excluded.api_secret,
                    api_passphrase = excluded.api_passphrase,
                    proxy_url = excluded.proxy_url,
                    updated_at = excluded.updated_at;
                """,
                (user_id, api_key, api_secret, api_passphrase, proxy_url, now_iso),
            )

    def bootstrap_legacy_admin(self, env_data: dict[str, str] | None = None) -> UserRecord | None:
        """Migrate legacy single-user .env auth + OKX keys into DB on first startup (idempotent)."""
        self.init_db()
        env_map = env_data or {}
        password = (env_map.get("QUANT_LAB_AUTH_PASS") or os.getenv("QUANT_LAB_AUTH_PASS") or "").strip()
        if not password:
            return None

        raw_user = (env_map.get("QUANT_LAB_AUTH_USER") or os.getenv("QUANT_LAB_AUTH_USER") or "admin").strip() or "admin"
        username = raw_user if _USERNAME_RE.match(raw_user) else "admin"
        now_iso = _utc_now_iso()
        pw_hash = hash_password(password)

        with self._session() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            cnt_row = conn.execute("SELECT COUNT(*) AS cnt FROM users;").fetchone()
            if cnt_row and int(cnt_row["cnt"]) > 0:
                conn.commit()
                return None

            cur = conn.execute(
                """
                INSERT INTO users (
                    username, display_name, password_hash, role,
                    is_active, is_legacy_owner, created_at, updated_at
                ) VALUES (?, ?, ?, 'admin', 1, 1, ?, ?);
                """,
                (username, f"{username} (管理员)", pw_hash, now_iso, now_iso),
            )
            uid = int(cur.lastrowid)
            self._import_env_credentials_unlocked(conn, uid, env_map, now_iso)
            row = conn.execute("SELECT * FROM users WHERE id = ?;", (uid,)).fetchone()
            conn.commit()
            return _row_to_user(row)

    def create_user(
        self,
        username: str,
        password: str,
        display_name: str = "",
        role: str = "user",
        is_legacy_owner: bool = False,
    ) -> UserRecord:
        """Create a new user (admin action)."""
        clean_user = self.validate_username(username)
        self.validate_password(password)
        clean_role = (role or "user").strip().lower()
        if clean_role not in ("admin", "user"):
            raise ValueError("角色必须为 admin 或 user")
        clean_display = (display_name or "").strip()[:64] or clean_user
        now_iso = _utc_now_iso()
        pw_hash = hash_password(password)

        self.init_db()
        with self._session() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            exists = conn.execute("SELECT id FROM users WHERE username = ?;", (clean_user,)).fetchone()
            if exists is not None:
                conn.rollback()
                raise ValueError("该用户名已被注册")
            cur = conn.execute(
                """
                INSERT INTO users (
                    username, display_name, password_hash, role,
                    is_active, is_legacy_owner, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 1, ?, ?, ?);
                """,
                (clean_user, clean_display, pw_hash, clean_role, 1 if is_legacy_owner else 0, now_iso, now_iso),
            )
            uid = int(cur.lastrowid)
            row = conn.execute("SELECT * FROM users WHERE id = ?;", (uid,)).fetchone()
            conn.commit()
            return _row_to_user(row)

    def register_user(
        self,
        username: str,
        password: str,
        display_name: str = "",
        env_data: dict[str, str] | None = None,
    ) -> UserRecord:
        """Self-register a new user. First user automatically becomes legacy-owner admin."""
        clean_user = self.validate_username(username)
        self.validate_password(password)
        clean_display = (display_name or "").strip()[:64] or clean_user
        now_iso = _utc_now_iso()
        pw_hash = hash_password(password)

        self.init_db()
        with self._session() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            exists = conn.execute("SELECT id FROM users WHERE username = ?;", (clean_user,)).fetchone()
            if exists is not None:
                conn.rollback()
                raise ValueError("该用户名已被注册")

            cnt_row = conn.execute("SELECT COUNT(*) AS cnt FROM users;").fetchone()
            is_first = bool(cnt_row and int(cnt_row["cnt"]) == 0)
            role = "admin" if is_first else "user"
            is_legacy_owner = 1 if is_first else 0

            cur = conn.execute(
                """
                INSERT INTO users (
                    username, display_name, password_hash, role,
                    is_active, is_legacy_owner, created_at, updated_at, last_login_at
                ) VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?);
                """,
                (clean_user, clean_display, pw_hash, role, is_legacy_owner, now_iso, now_iso, now_iso),
            )
            uid = int(cur.lastrowid)
            if is_first and env_data:
                self._import_env_credentials_unlocked(conn, uid, env_data, now_iso)
            row = conn.execute("SELECT * FROM users WHERE id = ?;", (uid,)).fetchone()
            conn.commit()
            return _row_to_user(row)

    def authenticate(self, username: str, password: str) -> tuple[UserRecord | None, str]:
        """Verify username & password. Returns (user, '') or (None, 'disabled'|'invalid')."""
        clean_user = (username or "").strip()
        if not clean_user or not password:
            return None, "invalid"
        self.init_db()
        with self._session() as conn:
            row = conn.execute("SELECT * FROM users WHERE username = ?;", (clean_user,)).fetchone()
            if row is None or not verify_password(password, str(row["password_hash"])):
                return None, "invalid"
            if not bool(row["is_active"]):
                return None, "disabled"
            now_iso = _utc_now_iso()
            conn.execute("UPDATE users SET last_login_at = ? WHERE id = ?;", (now_iso, int(row["id"])))
            updated = conn.execute("SELECT * FROM users WHERE id = ?;", (int(row["id"]),)).fetchone()
            conn.commit()
            return _row_to_user(updated), ""

    def get_user_by_id(self, user_id: int) -> UserRecord | None:
        self.init_db()
        with self._session() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?;", (int(user_id),)).fetchone()
            return _row_to_user(row) if row is not None else None

    def list_users(self) -> list[UserRecord]:
        self.init_db()
        with self._session() as conn:
            rows = conn.execute("SELECT * FROM users ORDER BY is_legacy_owner DESC, id ASC;").fetchall()
            return [_row_to_user(r) for r in rows]

    def update_user(
        self,
        user_id: int,
        *,
        display_name: str | None = None,
        role: str | None = None,
        is_active: bool | None = None,
        new_password: str | None = None,
    ) -> UserRecord:
        self.init_db()
        with self._session() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            row = conn.execute("SELECT * FROM users WHERE id = ?;", (int(user_id),)).fetchone()
            if row is None:
                conn.rollback()
                raise KeyError(f"未找到用户 ID: {user_id}")

            cur_role = str(row["role"])
            cur_active = bool(row["is_active"])
            next_display = (display_name.strip()[:64] or str(row["username"])) if display_name is not None else str(row["display_name"])
            next_role = cur_role
            if role is not None:
                clean_role = role.strip().lower()
                if clean_role not in ("admin", "user"):
                    conn.rollback()
                    raise ValueError("角色必须为 admin 或 user")
                next_role = clean_role
            next_active = cur_active if is_active is None else bool(is_active)

            # Prevent removing or disabling the last active administrator.
            if cur_role == "admin" and cur_active and (next_role != "admin" or not next_active):
                other_admins = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM users WHERE role = 'admin' AND is_active = 1 AND id != ?;",
                    (int(user_id),),
                ).fetchone()
                if not other_admins or int(other_admins["cnt"]) == 0:
                    conn.rollback()
                    raise ValueError("系统至少需要保留一名启用中的管理员")

            next_hash = str(row["password_hash"])
            if new_password is not None and new_password != "":
                self.validate_password(new_password)
                next_hash = hash_password(new_password)

            now_iso = _utc_now_iso()
            conn.execute(
                """
                UPDATE users
                SET display_name = ?, role = ?, is_active = ?, password_hash = ?, updated_at = ?
                WHERE id = ?;
                """,
                (next_display, next_role, 1 if next_active else 0, next_hash, now_iso, int(user_id)),
            )
            updated = conn.execute("SELECT * FROM users WHERE id = ?;", (int(user_id),)).fetchone()
            conn.commit()
            return _row_to_user(updated)

    def change_password(self, user_id: int, current_password: str, new_password: str) -> None:
        self.validate_password(new_password)
        self.init_db()
        with self._session() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            row = conn.execute("SELECT password_hash FROM users WHERE id = ?;", (int(user_id),)).fetchone()
            if row is None:
                conn.rollback()
                raise KeyError("未找到当前用户")
            if not verify_password(current_password, str(row["password_hash"])):
                conn.rollback()
                raise ValueError("当前密码不正确")
            now_iso = _utc_now_iso()
            conn.execute(
                "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?;",
                (hash_password(new_password), now_iso, int(user_id)),
            )
            conn.commit()

    def delete_user(self, user_id: int) -> None:
        self.init_db()
        with self._session() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            row = conn.execute("SELECT * FROM users WHERE id = ?;", (int(user_id),)).fetchone()
            if row is None:
                conn.rollback()
                raise KeyError(f"未找到用户 ID: {user_id}")
            if bool(row["is_legacy_owner"]):
                conn.rollback()
                raise ValueError("初始管理员账号不可删除")
            conn.execute("DELETE FROM user_credentials WHERE user_id = ?;", (int(user_id),))
            conn.execute("DELETE FROM users WHERE id = ?;", (int(user_id),))
            conn.commit()

    def get_raw_credentials(self, user_id: int) -> dict[str, str]:
        self.init_db()
        with self._session() as conn:
            row = conn.execute(
                "SELECT api_key, api_secret, api_passphrase, proxy_url, allowed_coins FROM user_credentials WHERE user_id = ?;",
                (int(user_id),),
            ).fetchone()
        if row is None:
            return {"api_key": "", "api_secret": "", "api_passphrase": "", "proxy_url": "", "allowed_coins": ""}
        return {
            "api_key": str(row["api_key"] or ""),
            "api_secret": str(row["api_secret"] or ""),
            "api_passphrase": str(row["api_passphrase"] or ""),
            "proxy_url": str(row["proxy_url"] or ""),
            "allowed_coins": str(row["allowed_coins"] or ""),
        }

    def get_masked_credentials(self, user_id: int) -> dict[str, Any]:
        raw = self.get_raw_credentials(user_id)
        has_key = bool(raw["api_key"])
        has_secret = bool(raw["api_secret"])
        has_pass = bool(raw["api_passphrase"])
        proxy = raw["proxy_url"]
        allowed = normalize_allowed_coins(raw.get("allowed_coins", ""))
        return {
            "has_api_key": has_key,
            "api_key_masked": _mask_secret(raw["api_key"]),
            "has_api_secret": has_secret,
            "has_passphrase": has_pass,
            "proxy_url": proxy,
            "proxy_source": "user_db" if proxy else "none",
            "allowed_coins": allowed,
            "allowed_coins_text": ", ".join(allowed),
            "all_configured": has_key and has_secret and has_pass,
        }

    def save_credentials(
        self,
        user_id: int,
        api_key: str | None = None,
        api_secret: str | None = None,
        api_passphrase: str | None = None,
        proxy_url: str | None = None,
        allowed_coins: str | None = None,
    ) -> dict[str, Any]:
        self.init_db()
        now_iso = _utc_now_iso()
        with self._session() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            row = conn.execute(
                "SELECT api_key, api_secret, api_passphrase, proxy_url, allowed_coins FROM user_credentials WHERE user_id = ?;",
                (int(user_id),),
            ).fetchone()
            cur = (
                {
                    "api_key": str(row["api_key"] or ""),
                    "api_secret": str(row["api_secret"] or ""),
                    "api_passphrase": str(row["api_passphrase"] or ""),
                    "proxy_url": str(row["proxy_url"] or ""),
                    "allowed_coins": str(row["allowed_coins"] or ""),
                }
                if row is not None
                else {"api_key": "", "api_secret": "", "api_passphrase": "", "proxy_url": "", "allowed_coins": ""}
            )
            next_key = api_key.strip() if api_key is not None and api_key.strip() else cur["api_key"]
            next_secret = api_secret.strip() if api_secret is not None and api_secret.strip() else cur["api_secret"]
            next_pass = (
                api_passphrase.strip()
                if api_passphrase is not None and api_passphrase.strip()
                else cur["api_passphrase"]
            )
            next_proxy = proxy_url.strip() if proxy_url is not None else cur["proxy_url"]
            next_allowed = (
                ",".join(normalize_allowed_coins(allowed_coins))
                if allowed_coins is not None
                else cur["allowed_coins"]
            )
            conn.execute(
                """
                INSERT INTO user_credentials (user_id, api_key, api_secret, api_passphrase, proxy_url, allowed_coins, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    api_key = excluded.api_key,
                    api_secret = excluded.api_secret,
                    api_passphrase = excluded.api_passphrase,
                    proxy_url = excluded.proxy_url,
                    allowed_coins = excluded.allowed_coins,
                    updated_at = excluded.updated_at;
                """,
                (int(user_id), next_key, next_secret, next_pass, next_proxy, next_allowed, now_iso),
            )
            conn.commit()
        return self.get_masked_credentials(user_id)


def resolve_tenant_workspace(root_dir: Path, user: UserRecord) -> TenantWorkspace:
    """Resolve isolated storage directories for a user (legacy owner uses root paths unchanged)."""
    root = Path(root_dir)
    if user.is_legacy_owner:
        ws = TenantWorkspace(
            user_id=int(user.id),
            is_legacy_owner=True,
            pods_path=root / DEFAULT_PODS_PATH,
            state_dir=root / DEFAULT_STATE_DIR,
            logs_dir=root / "logs",
            runtime_procs_path=root / DEFAULT_STATE_DIR / "runtime_procs.json",
            output_dir=root / "output",
            fills_db_path=root / DEFAULT_FILLS_DB_PATH,
        )
    else:
        base = root / DEFAULT_STATE_DIR / "tenants" / f"u{int(user.id)}"
        ws = TenantWorkspace(
            user_id=int(user.id),
            is_legacy_owner=False,
            pods_path=base / "pods.json",
            state_dir=base,
            logs_dir=base / "logs",
            runtime_procs_path=base / "runtime_procs.json",
            output_dir=base / "output",
            fills_db_path=base / "quant.db",
        )
        ws.state_dir.mkdir(parents=True, exist_ok=True)
        ws.logs_dir.mkdir(parents=True, exist_ok=True)
        ws.output_dir.mkdir(parents=True, exist_ok=True)
        if not ws.pods_path.exists():
            save_pods_config(
                PodPortfolioConfig(
                    version=1,
                    region="global",
                    close_on_stop=False,
                    total_budget_usdt=1000.0,
                    pods=[],
                ),
                ws.pods_path,
            )
        FillsDB(ws.fills_db_path).init_db()
    return ws
