"""Local FastAPI workbench backend for OKX Demo Trading and multi-coin backtesting."""

from __future__ import annotations

import asyncio
import base64
import ctypes
import hashlib
import hmac
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from decimal import Decimal
from decimal import ROUND_DOWN
from pathlib import Path
from typing import Any
from typing import Literal

import pandas as pd
import requests
import uvicorn
from fastapi import FastAPI
from fastapi import HTTPException
from fastapi import Request
from fastapi import Response
from fastapi.responses import FileResponse
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from pydantic import Field

from dataclasses import asdict

from backtest_pods import run_all_pods_backtest
from backtest_portfolio_trend import run_multi_coin_portfolio
from compare_strategies import compute_metrics
from config_store import get_masked_credentials
from config_store import load_local_env
from config_store import read_env_file
from config_store import resolve_proxy_url
from config_store import save_demo_credentials
from fills_db import DEFAULT_FILLS_DB_PATH
from fills_db import FillsDB
from fills_db import backfill_fills_from_logs
from pods_store import DEFAULT_PODS_PATH
from pods_store import DEFAULT_STATE_DIR
from pods_store import DEFAULT_STATE_PATH
from pods_store import PodConfig
from pods_store import PodPortfolioConfig
from pods_store import PodStateStore
from pods_store import detect_pod_conflicts
from pods_store import load_pods_config
from pods_store import pod_state_file
from pods_store import read_all_pod_ledgers
from pods_store import save_pods_config
from scripts.download_perp_and_funding import ensure_backtest_data
from strategies.registry import list_registered_strategies

ROOT_DIR = Path(__file__).resolve().parent
UI_PATH = ROOT_DIR / "ui" / "index.html"
OUTPUT_DIR = ROOT_DIR / "output"
LOGS_DIR = ROOT_DIR / "logs"
CONSOLE_LOG_PATH = LOGS_DIR / "okx_demo_console.log"
RUNTIME_PROCS_PATH = ROOT_DIR / DEFAULT_STATE_DIR / "runtime_procs.json"
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

app = FastAPI(title="Quant Lab Workbench", version="0.1.0")
load_local_env(override=False)
FillsDB(ROOT_DIR / DEFAULT_FILLS_DB_PATH).init_db()

AUTH_COOKIE_NAME = "quant_lab_session"
AUTH_TTL_SECONDS = 7 * 24 * 3600
AUTH_RATE_WINDOW = 300
AUTH_RATE_MAX_FAILS = 10
_AUTH_FAIL_LOCK = threading.Lock()
_auth_failures: dict[str, list[float]] = {}


def _get_auth_config() -> tuple[str, str, str]:
    """Return (username, password, signing_secret) from env or local .env."""
    env_data = read_env_file()
    user = (os.getenv("QUANT_LAB_AUTH_USER") or env_data.get("QUANT_LAB_AUTH_USER") or "admin").strip() or "admin"
    password = (os.getenv("QUANT_LAB_AUTH_PASS") or env_data.get("QUANT_LAB_AUTH_PASS") or "").strip()
    secret = (os.getenv("QUANT_LAB_AUTH_SECRET") or env_data.get("QUANT_LAB_AUTH_SECRET") or "").strip()
    if password and not secret:
        secret = hashlib.sha256(f"quant-lab-session-v1:{user}:{password}".encode("utf-8")).hexdigest()
    return user, password, secret


def _make_session_token(username: str, secret: str, expires_at: int) -> str:
    payload_raw = f"{username}:{expires_at}".encode("utf-8")
    payload_b64 = base64.urlsafe_b64encode(payload_raw).decode("ascii").rstrip("=")
    sig = hmac.new(secret.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{payload_b64}.{sig}"


def _verify_session_token(token: str, expected_user: str, secret: str) -> bool:
    if not token or "." not in token or not secret:
        return False
    payload_b64, sig = token.split(".", 1)
    expected_sig = hmac.new(secret.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        return False
    try:
        padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
        user_part, exp_part = decoded.rsplit(":", 1)
        expires_at = int(exp_part)
    except Exception:
        return False
    if not hmac.compare_digest(user_part, expected_user):
        return False
    return int(time.time()) < expires_at


def _is_request_authenticated(request: Request) -> tuple[bool, bool, str | None]:
    user, password, secret = _get_auth_config()
    if not password:
        return False, True, None
    token = request.cookies.get(AUTH_COOKIE_NAME, "")
    ok = _verify_session_token(token, user, secret)
    return True, ok, user if ok else None


def _client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "").strip()
    if fwd:
        first = fwd.split(",", 1)[0].strip()
        if first:
            return first
    return request.client.host if request.client else "unknown"


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    path = request.url.path
    if not path.startswith("/api/") or path.startswith("/api/auth/"):
        return await call_next(request)
    auth_enabled, authenticated, _ = _is_request_authenticated(request)
    if auth_enabled and not authenticated:
        return JSONResponse(status_code=401, content={"detail": "未登录或会话已过期，请先登录"})
    return await call_next(request)


class AuthLoginPayload(BaseModel):
    username: str
    password: str


class CredentialsPayload(BaseModel):
    api_key: str | None = None
    api_secret: str | None = None
    api_passphrase: str | None = None
    proxy_url: str | None = None


class DemoStartPayload(BaseModel):
    coins: list[str] = Field(default_factory=lambda: ["BTC", "ETH", "SOL"])
    risk: float = Field(default=0.006, gt=0.0, le=0.05)
    max_leverage: float = Field(default=0.80, gt=0.0, le=3.0)
    donchian: int = Field(default=25, ge=5, le=100)
    er: float = Field(default=0.28, ge=0.0, le=1.0)
    trail: float = Field(default=3.0, gt=0.5, le=10.0)
    daily_loss_limit: float = Field(default=0.03, ge=0.0, le=0.5)
    margin_mode: Literal["cross", "isolated"] = "cross"
    region: Literal["global", "eea", "us"] = "global"
    close_on_stop: bool = False


class BacktestRunPayload(BaseModel):
    coins: list[str] = Field(default_factory=lambda: ["BTC", "ETH", "SOL"])
    exchange: Literal["okx", "binance"] = "okx"
    period: Literal["2024", "2026"] = "2026"
    donchian: int = Field(default=25, ge=5, le=100)
    er: float = Field(default=0.28, ge=0.0, le=1.0)
    trail: float = Field(default=3.0, gt=0.5, le=10.0)
    risk: float = Field(default=0.006, gt=0.0, le=0.05)
    max_leverage: float = Field(default=0.80, gt=0.0, le=3.0)


class PodItemPayload(BaseModel):
    pod_id: str
    name: str
    enabled: bool = True
    account: str = "default"
    initial_capital_usdt: float = Field(default=100.0, gt=0.0)
    margin_mode: Literal["isolated", "cross"] = "isolated"
    leverage: int = Field(default=3, ge=1, le=20)
    strategy_id: str = "perp_atr_trend"
    timeframe: Literal["5M", "15M", "1H", "4H", "1D"] = "4H"
    coins: list[str] = Field(default_factory=lambda: ["BTC"])
    daily_loss_limit_pct: float = Field(default=0.03, ge=0.0, le=0.5)
    params: dict[str, Any] = Field(default_factory=dict)


class PodsPortfolioPayload(BaseModel):
    version: int = 1
    region: Literal["global", "eea", "us"] = "global"
    close_on_stop: bool = False
    total_budget_usdt: float = Field(default=1000.0, gt=0.0)
    pods: list[PodItemPayload] = Field(default_factory=list)


class BudgetUpdatePayload(BaseModel):
    total_budget_usdt: float = Field(gt=0.0)


class PodsBacktestPayload(BaseModel):
    exchange: Literal["okx", "binance"] = "okx"


def _safe_pod_slug(pod_id: str) -> str:
    return "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in pod_id.strip()) or "pod"


def _is_pid_alive(pid: int | None) -> bool:
    """Check whether an OS process with ``pid`` is currently running (still active)."""
    if pid is None or pid <= 0:
        return False
    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong(0)
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
            return bool(ok and exit_code.value == STILL_ACTIVE)
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(int(pid), 0)
    except OSError:
        return False
    stat_path = Path(f"/proc/{int(pid)}/stat")
    if stat_path.exists():
        try:
            stat_txt = stat_path.read_text(encoding="utf-8", errors="ignore")
            rparen = stat_txt.rfind(")")
            if rparen != -1:
                after = stat_txt[rparen + 2 :].lstrip()
                if after.startswith("Z"):
                    try:
                        os.waitpid(int(pid), os.WNOHANG)
                    except (ChildProcessError, OSError):
                        pass
                    return False
        except OSError:
            pass
    return True


def _terminate_pid_tree(pid: int) -> None:
    """Gracefully terminate a detached process tree, falling back to force kill if needed."""
    if not _is_pid_alive(pid):
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T"], capture_output=True, timeout=6)
        deadline = time.time() + 3.0
        while time.time() < deadline:
            if not _is_pid_alive(pid):
                return
            time.sleep(0.2)
        if _is_pid_alive(pid):
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=6)
        return
    try:
        os.kill(int(pid), 15)
    except OSError:
        return
    deadline = time.time() + 3.0
    while time.time() < deadline:
        try:
            os.waitpid(int(pid), os.WNOHANG)
        except (ChildProcessError, OSError):
            pass
        if not _is_pid_alive(pid):
            return
        time.sleep(0.2)
    try:
        os.kill(int(pid), 9)
        try:
            os.waitpid(int(pid), os.WNOHANG)
        except (ChildProcessError, OSError):
            pass
    except OSError:
        pass


class _DemoProcessManager:
    """Persistent PID-registry supervisor for detached per-pod run_okx_demo.py processes."""

    def __init__(self, registry_path: Path = RUNTIME_PROCS_PATH) -> None:
        self._lock = threading.Lock()
        self._registry_path = registry_path

    def _build_child_env(self) -> dict[str, str]:
        env = os.environ.copy()
        env.update(read_env_file())
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUNBUFFERED"] = "1"
        return env

    def _pod_log_path(self, pod_id: str) -> Path:
        return LOGS_DIR / f"pod_{_safe_pod_slug(pod_id)}_console.log"

    def _read_registry_unlocked(self) -> dict[str, dict[str, Any]]:
        if not self._registry_path.exists():
            return {}
        try:
            data = json.loads(self._registry_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _write_registry_unlocked(self, data: dict[str, dict[str, Any]]) -> None:
        self._registry_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._registry_path.with_suffix(self._registry_path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self._registry_path)

    def _entry_to_status(self, pod_id: str, entry: dict[str, Any] | None) -> tuple[dict[str, Any], bool]:
        """Convert registry entry to live status; returns (status_dict, registry_dirty)."""
        if entry is None:
            return (
                {
                    "pod_id": pod_id,
                    "running": False,
                    "pid": None,
                    "started_at": None,
                    "exit_code": None,
                },
                False,
            )
        raw_pid = entry.get("pid")
        alive = _is_pid_alive(int(raw_pid)) if raw_pid else False
        dirty = False
        if raw_pid and not alive:
            entry["pid"] = None
            if entry.get("exit_code") is None:
                entry["exit_code"] = 0
            dirty = True
        return (
            {
                "pod_id": pod_id,
                "running": alive,
                "pid": int(raw_pid) if alive and raw_pid else None,
                "started_at": entry.get("started_at"),
                "exit_code": None if alive else entry.get("exit_code"),
            },
            dirty,
        )

    def pod_status(self, pod_id: str) -> dict[str, Any]:
        with self._lock:
            reg = self._read_registry_unlocked()
            st, dirty = self._entry_to_status(pod_id, reg.get(pod_id))
            if dirty:
                self._write_registry_unlocked(reg)
            return st

    def status(self) -> dict[str, Any]:
        with self._lock:
            reg = self._read_registry_unlocked()
            pods_map: dict[str, dict[str, Any]] = {}
            any_dirty = False
            for pid_key, entry in reg.items():
                st, dirty = self._entry_to_status(pid_key, entry)
                pods_map[pid_key] = st
                any_dirty = any_dirty or dirty
            if any_dirty:
                self._write_registry_unlocked(reg)
        running_pids = [st["pid"] for st in pods_map.values() if st["running"] and st["pid"]]
        running_count = sum(1 for st in pods_map.values() if st["running"])
        started_times = [st["started_at"] for st in pods_map.values() if st["running"] and st["started_at"]]
        return {
            "running": running_count > 0,
            "running_count": running_count,
            "pid": running_pids[0] if running_pids else None,
            "started_at": min(started_times) if started_times else None,
            "exit_code": None,
            "pods": pods_map,
        }

    def start_pod(self, pod_id: str, pods_path: Path = DEFAULT_PODS_PATH) -> dict[str, Any]:
        cfg = load_pods_config(pods_path, create_if_missing=True)
        matches = [p for p in cfg.pods if p.pod_id == pod_id]
        if not matches:
            raise HTTPException(status_code=404, detail=f"未找到独立仓: {pod_id}")
        if not matches[0].enabled:
            raise HTTPException(
                status_code=400,
                detail=f"独立仓 {pod_id} 未勾选启用，请先勾选启用并保存后再启动。",
            )

        creds = get_masked_credentials()
        if not creds["all_configured"]:
            raise HTTPException(
                status_code=400,
                detail="请先填写并保存 OKX 模拟盘 API Key / Secret / Passphrase",
            )

        state_file = ROOT_DIR / pod_state_file(pod_id, DEFAULT_STATE_DIR)
        log_path = self._pod_log_path(pod_id)
        LOGS_DIR.mkdir(parents=True, exist_ok=True)

        with self._lock:
            reg = self._read_registry_unlocked()
            cur = reg.get(pod_id)
            if cur and _is_pid_alive(cur.get("pid")):
                raise HTTPException(status_code=409, detail=f"独立仓 {pod_id} 已在运行中")

            cmd = [
                sys.executable,
                "-u",
                str(ROOT_DIR / "run_okx_demo.py"),
                "--pods-config",
                str(pods_path),
                "--pod-id",
                pod_id,
                "--pods-state",
                str(state_file),
            ]
            ts_now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            popen_kwargs: dict[str, Any] = {
                "cwd": str(ROOT_DIR),
                "env": self._build_child_env(),
                "stdin": subprocess.DEVNULL,
                "stderr": subprocess.STDOUT,
                "close_fds": True,
            }
            if os.name == "nt":
                popen_kwargs["creationflags"] = (
                    subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
                )
            else:
                popen_kwargs["start_new_session"] = True

            log_f = log_path.open("a", encoding="utf-8")
            try:
                log_f.write(f"{ts_now} [INFO] {pod_id}: 启动独立仓节点 ({matches[0].name})\n")
                log_f.flush()
                proc = subprocess.Popen(cmd, stdout=log_f, **popen_kwargs)
            finally:
                log_f.close()

            reg[pod_id] = {
                "pod_id": pod_id,
                "pid": proc.pid,
                "started_at": ts_now,
                "log_path": str(log_path),
                "exit_code": None,
            }
            self._write_registry_unlocked(reg)
            st, _ = self._entry_to_status(pod_id, reg[pod_id])
            return st

    def stop_pod(self, pod_id: str) -> dict[str, Any]:
        with self._lock:
            reg = self._read_registry_unlocked()
            entry = reg.get(pod_id)
            raw_pid = entry.get("pid") if entry else None
            log_path = Path(entry["log_path"]) if entry and entry.get("log_path") else self._pod_log_path(pod_id)

        if raw_pid and _is_pid_alive(int(raw_pid)):
            _terminate_pid_tree(int(raw_pid))
            ts_stop = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            try:
                log_path.parent.mkdir(parents=True, exist_ok=True)
                with log_path.open("a", encoding="utf-8") as log_f:
                    log_f.write(f"{ts_stop} [INFO] {pod_id}: 已停止独立仓节点 (pid={raw_pid})\n")
            except Exception:
                pass

        with self._lock:
            reg = self._read_registry_unlocked()
            entry = reg.get(pod_id)
            if entry is not None:
                entry["pid"] = None
                entry["exit_code"] = 0
                self._write_registry_unlocked(reg)
            st, _ = self._entry_to_status(pod_id, entry)
            return st

    def start_all_enabled(self, pods_path: Path = DEFAULT_PODS_PATH) -> dict[str, Any]:
        cfg = load_pods_config(pods_path, create_if_missing=True)
        enabled = cfg.enabled_pods()
        if not enabled:
            raise HTTPException(status_code=400, detail="请至少启用一个独立仓")

        creds = get_masked_credentials()
        if not creds["all_configured"]:
            raise HTTPException(
                status_code=400,
                detail="请先填写并保存 OKX 模拟盘 API Key / Secret / Passphrase",
            )

        for p in enabled:
            if not self.pod_status(p.pod_id)["running"]:
                self.start_pod(p.pod_id, pods_path=pods_path)
        return self.status()

    def stop_all(self) -> dict[str, Any]:
        with self._lock:
            reg = self._read_registry_unlocked()
            pod_ids = [
                pid_key
                for pid_key, entry in reg.items()
                if entry.get("pid") and _is_pid_alive(int(entry["pid"]))
            ]
        for pid_key in pod_ids:
            self.stop_pod(pid_key)
        return self.status()

    def start(self, payload: DemoStartPayload) -> dict[str, Any]:
        return self.start_all_enabled(ROOT_DIR / DEFAULT_PODS_PATH)

    def start_pods(self, pods_path: Path = DEFAULT_PODS_PATH) -> dict[str, Any]:
        return self.start_all_enabled(pods_path)

    def stop(self) -> dict[str, Any]:
        return self.stop_all()

    def logs(self, pod_id: str | None = None) -> list[str]:
        if pod_id:
            lp = self._pod_log_path(pod_id)
            if lp.exists():
                lines = lp.read_text(encoding="utf-8", errors="replace").splitlines()
                return [_ANSI_RE.sub("", line) for line in lines[-250:]]
            return []

        merged: list[str] = []
        if LOGS_DIR.exists():
            for lp in sorted(LOGS_DIR.glob("pod_*_console.log")):
                lines = lp.read_text(encoding="utf-8", errors="replace").splitlines()
                merged.extend(_ANSI_RE.sub("", line) for line in lines[-100:])
        if not merged and CONSOLE_LOG_PATH.exists():
            lines = CONSOLE_LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()
            merged.extend(_ANSI_RE.sub("", line) for line in lines[-200:])
        return merged[-300:]


_demo_mgr = _DemoProcessManager()


def _clean_records(df: pd.DataFrame) -> list[dict[str, Any]]:
    records = df.to_dict(orient="records")
    cleaned: list[dict[str, Any]] = []
    for row in records:
        out_row: dict[str, Any] = {}
        for k, v in row.items():
            if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
                out_row[k] = None
            elif pd.isna(v):
                out_row[k] = None
            else:
                out_row[k] = v
        cleaned.append(out_row)
    return cleaned


def _read_csv_records(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return _clean_records(pd.read_csv(path))


def _read_equity_curves(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"dates": [], "series": {}}
    df = pd.read_csv(path)
    if df.empty:
        return {"dates": [], "series": {}}
    date_col = df.columns[0]
    dates = [str(x)[:10] for x in df[date_col].tolist()]
    series: dict[str, list[float | None]] = {}
    for col in df.columns[1:]:
        vals: list[float | None] = []
        for v in df[col].tolist():
            if pd.isna(v):
                vals.append(None)
            else:
                vals.append(round(float(v), 2))
        series[col] = vals
    return {"dates": dates, "series": series}


@app.get("/")
def serve_index() -> FileResponse:
    if not UI_PATH.exists():
        raise HTTPException(status_code=404, detail="UI index.html not found")
    return FileResponse(UI_PATH)


@app.get("/api/auth/status")
def api_auth_status(request: Request) -> dict[str, Any]:
    auth_enabled, authenticated, username = _is_request_authenticated(request)
    return {
        "auth_enabled": auth_enabled,
        "authenticated": authenticated,
        "username": username,
    }


@app.post("/api/auth/login")
def api_auth_login(payload: AuthLoginPayload, request: Request, response: Response) -> dict[str, Any]:
    expected_user, expected_pass, secret = _get_auth_config()
    if not expected_pass:
        return {"ok": True, "username": expected_user}

    ip = _client_ip(request)
    now = time.time()
    with _AUTH_FAIL_LOCK:
        recent = [t for t in _auth_failures.get(ip, []) if now - t < AUTH_RATE_WINDOW]
        _auth_failures[ip] = recent
        if len(recent) >= AUTH_RATE_MAX_FAILS:
            raise HTTPException(status_code=429, detail="登录失败次数过多，请 5 分钟后再试")

    user_ok = hmac.compare_digest(payload.username.strip(), expected_user)
    pass_ok = hmac.compare_digest(payload.password, expected_pass)
    if not (user_ok and pass_ok):
        with _AUTH_FAIL_LOCK:
            recent = [t for t in _auth_failures.get(ip, []) if now - t < AUTH_RATE_WINDOW]
            recent.append(now)
            _auth_failures[ip] = recent
        raise HTTPException(status_code=401, detail="用户名或密码错误")

    with _AUTH_FAIL_LOCK:
        _auth_failures.pop(ip, None)

    expires_at = int(now) + AUTH_TTL_SECONDS
    token = _make_session_token(expected_user, secret, expires_at)
    is_https = (
        request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto", "").split(",", 1)[0].strip().lower() == "https"
    )
    response.set_cookie(
        key=AUTH_COOKIE_NAME,
        value=token,
        max_age=AUTH_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        secure=is_https,
        path="/",
    )
    return {"ok": True, "username": expected_user}


@app.post("/api/auth/logout")
def api_auth_logout(response: Response) -> dict[str, Any]:
    response.delete_cookie(key=AUTH_COOKIE_NAME, path="/")
    return {"ok": True}


@app.get("/api/credentials")
def api_get_credentials() -> dict[str, Any]:
    return get_masked_credentials()


@app.post("/api/credentials")
def api_save_credentials(payload: CredentialsPayload) -> dict[str, Any]:
    return save_demo_credentials(
        api_key=payload.api_key,
        api_secret=payload.api_secret,
        api_passphrase=payload.api_passphrase,
        proxy_url=payload.proxy_url,
    )


@app.get("/api/demo/status")
def api_demo_status() -> dict[str, Any]:
    return _demo_mgr.status()


@app.post("/api/demo/check")
async def api_demo_check() -> dict[str, Any]:
    def _run_check() -> dict[str, Any]:
        env = os.environ.copy()
        env.update(read_env_file())
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.run(
            [sys.executable, str(ROOT_DIR / "run_okx_demo.py"), "--check"],
            cwd=str(ROOT_DIR),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        output = (proc.stdout or "") + (("\n" + proc.stderr) if proc.stderr else "")
        return {"exit_code": proc.returncode, "output": _ANSI_RE.sub("", output).strip()}

    return await asyncio.to_thread(_run_check)


@app.post("/api/demo/start")
def api_demo_start(payload: DemoStartPayload) -> dict[str, Any]:
    return _demo_mgr.start(payload)


@app.post("/api/demo/stop")
def api_demo_stop() -> dict[str, Any]:
    return _demo_mgr.stop_all()


@app.get("/api/demo/logs")
def api_demo_logs(pod_id: str | None = None) -> dict[str, list[str]]:
    return {"lines": _demo_mgr.logs(pod_id=pod_id)}


@app.get("/api/backtest/data")
def api_backtest_data() -> dict[str, Any]:
    return {
        "portfolio_comparison": _read_csv_records(OUTPUT_DIR / "portfolio_comparison.csv"),
        "comparison_summary": _read_csv_records(OUTPUT_DIR / "comparison_summary.csv"),
        "sensitivity_grid": _read_csv_records(OUTPUT_DIR / "parameter_sensitivity_grid.csv"),
        "equity_2024": _read_equity_curves(OUTPUT_DIR / "portfolio_equity_2024.csv"),
        "equity_2026": _read_equity_curves(OUTPUT_DIR / "portfolio_equity_2026.csv"),
    }


_BACKTEST_DATA_LOCK = threading.Lock()


def _ensure_backtest_data_locked(coins: list[str], exchange: str, periods: list[str]) -> list[str]:
    if not coins:
        return []
    proxy_url, _ = resolve_proxy_url()
    with _BACKTEST_DATA_LOCK:
        return ensure_backtest_data(
            coins=coins,
            exchange=exchange,
            periods=periods,
            data_dir=ROOT_DIR / "data",
            proxy_url=proxy_url or None,
        )


@app.post("/api/backtest/run")
async def api_backtest_run(payload: BacktestRunPayload) -> dict[str, Any]:
    coins = [c.strip().upper() for c in payload.coins if c.strip()]
    if not coins:
        raise HTTPException(status_code=400, detail="请至少选择一个币种")

    def _run_bt() -> dict[str, Any]:
        downloaded = _ensure_backtest_data_locked(coins, payload.exchange, [payload.period])
        res = run_multi_coin_portfolio(
            name=f"Custom {'+'.join(coins)} ({payload.exchange.upper()})",
            coins=coins,
            exchange=payload.exchange,
            period=payload.period,
            donchian_period=payload.donchian,
            er_threshold=payload.er,
            trail_atr_mult=payload.trail,
            risk_per_trade=payload.risk,
            max_leverage=payload.max_leverage,
        )
        period_label = "2024" if payload.period == "2024" else "2026-YTD"
        metrics = compute_metrics(
            period_label,
            res.name,
            res.daily_equity,
            res.trades,
            res.total_fees,
            res.net_funding,
            res.win_rate_pct,
        )
        eq = res.daily_equity
        dd = ((eq / eq.cummax()) - 1.0) * 100.0
        breakdown = {
            coin: {
                "trades": int(st["trades"]),
                "wins": int(st["wins"]),
                "fees": round(float(st["fees"]), 2),
                "funding": round(float(st["funding"]), 2),
                "net_pnl": round(float(st["net_pnl"]), 2),
            }
            for coin, st in res.coin_breakdown.items()
        }
        return {
            "metrics": metrics,
            "coin_breakdown": breakdown,
            "dates": [ts.strftime("%Y-%m-%d") for ts in eq.index],
            "equity": [round(float(v), 2) for v in eq.values],
            "drawdown": [round(float(v), 2) for v in dd.values],
            "downloaded_files": downloaded,
        }

    try:
        return await asyncio.to_thread(_run_bt)
    except requests.RequestException as exc:
        raise HTTPException(status_code=502, detail=f"自动下载历史行情失败: {exc}") from exc
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _pod_open_position_qty(pod_id: str) -> float:
    """Return max absolute virtual open position qty across all instruments for a pod."""
    ledger = read_all_pod_ledgers(ROOT_DIR / DEFAULT_STATE_DIR)
    max_qty = 0.0
    for st in ledger.values():
        if str(st.get("pod_id", "")) == pod_id:
            try:
                max_qty = max(max_qty, abs(float(st.get("virtual_qty", 0.0))))
            except (TypeError, ValueError):
                continue
    return max_qty


def _params_equal(a: dict[str, Any], b: dict[str, Any]) -> bool:
    if set(a.keys()) != set(b.keys()):
        return False
    for k in a:
        va, vb = a[k], b[k]
        if isinstance(va, (int, float)) and isinstance(vb, (int, float)):
            if abs(float(va) - float(vb)) > 1e-9:
                return False
        elif va != vb:
            return False
    return True


def _trading_fields_changed(old_pod: PodConfig, new_pod: PodConfig) -> bool:
    """Return True if any non-display/non-enabled trading field differs."""
    return any(
        [
            old_pod.account != new_pod.account,
            abs(float(old_pod.initial_capital_usdt) - float(new_pod.initial_capital_usdt)) > 1e-9,
            old_pod.margin_mode != new_pod.margin_mode,
            old_pod.leverage != new_pod.leverage,
            old_pod.strategy_id != new_pod.strategy_id,
            old_pod.timeframe != new_pod.timeframe,
            old_pod.coins != new_pod.coins,
            abs(float(old_pod.daily_loss_limit_pct) - float(new_pod.daily_loss_limit_pct)) > 1e-9,
            not _params_equal(old_pod.params or {}, new_pod.params or {}),
        ]
    )


def _pods_snapshot() -> dict[str, Any]:
    cfg = load_pods_config(ROOT_DIR / DEFAULT_PODS_PATH, create_if_missing=True)
    ledger = read_all_pod_ledgers(ROOT_DIR / DEFAULT_STATE_DIR)
    proc_st = _demo_mgr.status()
    running_ids = {pid for pid, s in (proc_st.get("pods") or {}).items() if s.get("running")}
    return {
        "config": {
            "version": cfg.version,
            "region": cfg.region,
            "close_on_stop": cfg.close_on_stop,
            "total_budget_usdt": cfg.total_budget_usdt,
            "pods": [asdict(p) for p in cfg.pods],
        },
        "warnings": detect_pod_conflicts(cfg, running_pod_ids=running_ids),
        "ledger": ledger,
        "fill_counts": FillsDB(ROOT_DIR / DEFAULT_FILLS_DB_PATH).count_by_pod(),
        "proc_status": proc_st,
        "backtest_summary": _read_csv_records(OUTPUT_DIR / "pods_backtest_summary.csv"),
        "equity_2024": _read_equity_curves(OUTPUT_DIR / "pods_equity_2024.csv"),
        "equity_2026": _read_equity_curves(OUTPUT_DIR / "pods_equity_2026.csv"),
    }


@app.get("/api/strategies")
def api_strategies() -> dict[str, Any]:
    return {"strategies": list_registered_strategies()}


@app.get("/api/pods")
def api_get_pods() -> dict[str, Any]:
    return _pods_snapshot()


@app.post("/api/pods")
def api_save_pods(payload: PodsPortfolioPayload) -> dict[str, Any]:
    try:
        old_cfg = load_pods_config(ROOT_DIR / DEFAULT_PODS_PATH, create_if_missing=True)
        old_map = {p.pod_id: p for p in old_cfg.pods}
        new_pods = [PodConfig(**item.model_dump()).normalized() for item in payload.pods]
        new_map = {p.pod_id: p for p in new_pods}

        proc_st = _demo_mgr.status()
        running_ids = {pid for pid, s in (proc_st.get("pods") or {}).items() if s.get("running")}
        for pid in running_ids:
            if pid not in new_map:
                raise HTTPException(status_code=400, detail=f"独立仓 {pid} 正在运行中，禁止删除，请先停止。")
            npod = new_map[pid]
            if not npod.enabled:
                raise HTTPException(status_code=400, detail=f"独立仓 {pid} 正在运行中，禁止取消启用，请先停止。")
            opd = old_map.get(pid)
            if opd is not None and _trading_fields_changed(opd, npod) and _pod_open_position_qty(pid) > 1e-9:
                raise HTTPException(
                    status_code=409,
                    detail=f"独立仓 {pid} 当前仍有未平持仓，为保护移动止损与保证金已拦截交易参数修改；请平仓停止后再调参。",
                )

        cfg = PodPortfolioConfig(
            version=payload.version,
            region=payload.region,
            close_on_stop=payload.close_on_stop,
            total_budget_usdt=payload.total_budget_usdt,
            pods=new_pods,
        )
        save_pods_config(cfg, ROOT_DIR / DEFAULT_PODS_PATH)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _pods_snapshot()


@app.post("/api/pods/create")
def api_create_pod(payload: PodItemPayload) -> dict[str, Any]:
    try:
        cfg = load_pods_config(ROOT_DIR / DEFAULT_PODS_PATH, create_if_missing=True)
        new_pod = PodConfig(**payload.model_dump()).normalized()
        cfg.pods.append(new_pod)
        save_pods_config(cfg, ROOT_DIR / DEFAULT_PODS_PATH)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _pods_snapshot()


@app.patch("/api/pods/budget")
def api_update_pods_budget(payload: BudgetUpdatePayload) -> dict[str, Any]:
    try:
        cfg = load_pods_config(ROOT_DIR / DEFAULT_PODS_PATH, create_if_missing=True)
        cfg.total_budget_usdt = float(payload.total_budget_usdt)
        save_pods_config(cfg, ROOT_DIR / DEFAULT_PODS_PATH)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _pods_snapshot()


@app.put("/api/pods/{pod_id}")
def api_update_single_pod(pod_id: str, payload: PodItemPayload) -> dict[str, Any]:
    cfg = load_pods_config(ROOT_DIR / DEFAULT_PODS_PATH, create_if_missing=True)
    idx = next((i for i, p in enumerate(cfg.pods) if p.pod_id == pod_id), None)
    if idx is None:
        raise HTTPException(status_code=404, detail=f"未找到独立仓: {pod_id}")

    old_pod = cfg.pods[idx]
    try:
        raw = payload.model_dump()
        raw["pod_id"] = pod_id
        new_pod = PodConfig(**raw).normalized()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    is_running = bool(_demo_mgr.pod_status(pod_id).get("running"))
    trading_changed = _trading_fields_changed(old_pod, new_pod)

    if is_running:
        if not new_pod.enabled:
            raise HTTPException(status_code=400, detail="该仓位正在运行中，禁止取消启用，请先停止。")
        if trading_changed and _pod_open_position_qty(pod_id) > 1e-9:
            raise HTTPException(
                status_code=409,
                detail="该仓位当前仍有未平持仓，为保护移动止损与保证金已拦截交易参数修改；仅允许修改仓位名称，或平仓停止后再调参。",
            )

    cfg.pods[idx] = new_pod
    try:
        save_pods_config(cfg, ROOT_DIR / DEFAULT_PODS_PATH)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    restarted = False
    if is_running and trading_changed:
        # Re-check ledger right before restart to guard against fills during editing.
        if _pod_open_position_qty(pod_id) > 1e-9:
            cfg.pods[idx] = old_pod
            save_pods_config(cfg, ROOT_DIR / DEFAULT_PODS_PATH)
            raise HTTPException(
                status_code=409,
                detail="保存瞬间检测到该仓刚刚开仓，已自动回滚并拦截重启以保护持仓。",
            )
        _demo_mgr.stop_pod(pod_id)
        _demo_mgr.start_pod(pod_id, ROOT_DIR / DEFAULT_PODS_PATH)
        restarted = True

    snap = _pods_snapshot()
    snap["restarted"] = restarted
    return snap


@app.delete("/api/pods/{pod_id}")
def api_delete_pod(pod_id: str) -> dict[str, Any]:
    cfg = load_pods_config(ROOT_DIR / DEFAULT_PODS_PATH, create_if_missing=True)
    idx = next((i for i, p in enumerate(cfg.pods) if p.pod_id == pod_id), None)
    if idx is None:
        raise HTTPException(status_code=404, detail=f"未找到独立仓: {pod_id}")

    if _demo_mgr.pod_status(pod_id).get("running"):
        raise HTTPException(status_code=400, detail="该仓位正在运行中，请先停止后再删除。")
    if _pod_open_position_qty(pod_id) > 1e-9:
        raise HTTPException(status_code=400, detail="该仓位账本仍有未平持仓，请先平仓后再删除。")

    cfg.pods.pop(idx)
    try:
        save_pods_config(cfg, ROOT_DIR / DEFAULT_PODS_PATH)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _pods_snapshot()


@app.post("/api/pods/backtest")
async def api_pods_backtest(payload: PodsBacktestPayload) -> dict[str, Any]:
    def _run() -> dict[str, Any]:
        cfg = load_pods_config(ROOT_DIR / DEFAULT_PODS_PATH, create_if_missing=True)
        skipped_pods = [
            f"{p.pod_id} ({p.timeframe})"
            for p in cfg.enabled_pods()
            if p.timeframe.strip().upper() in ("5M", "5MIN", "15M", "15MIN")
        ]
        bt_coins = [
            c
            for p in cfg.enabled_pods()
            if p.timeframe.strip().upper() not in ("5M", "5MIN", "15M", "15MIN")
            for c in p.coins
        ]
        downloaded = _ensure_backtest_data_locked(bt_coins, payload.exchange, ["2024", "2026"])
        run_all_pods_backtest(ROOT_DIR / DEFAULT_PODS_PATH, exchange=payload.exchange)
        snap = _pods_snapshot()
        snap["skipped_pods"] = skipped_pods
        snap["downloaded_files"] = downloaded
        return snap

    try:
        return await asyncio.to_thread(_run)
    except requests.RequestException as exc:
        raise HTTPException(status_code=502, detail=f"自动下载历史行情失败: {exc}") from exc
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/pods/demo/check")
async def api_pods_demo_check() -> dict[str, Any]:
    def _run_check() -> dict[str, Any]:
        env = os.environ.copy()
        env.update(read_env_file())
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT_DIR / "run_okx_demo.py"),
                "--check",
                "--pods-config",
                str(ROOT_DIR / DEFAULT_PODS_PATH),
            ],
            cwd=str(ROOT_DIR),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        output = (proc.stdout or "") + (("\n" + proc.stderr) if proc.stderr else "")
        return {"exit_code": proc.returncode, "output": _ANSI_RE.sub("", output).strip()}

    return await asyncio.to_thread(_run_check)


@app.post("/api/pods/demo/start")
def api_pods_demo_start() -> dict[str, Any]:
    return _demo_mgr.start_all_enabled(ROOT_DIR / DEFAULT_PODS_PATH)


@app.post("/api/pods/start-all")
def api_pods_start_all() -> dict[str, Any]:
    return _demo_mgr.start_all_enabled(ROOT_DIR / DEFAULT_PODS_PATH)


@app.post("/api/pods/stop-all")
def api_pods_stop_all() -> dict[str, Any]:
    return _demo_mgr.stop_all()


@app.post("/api/pods/{pod_id}/start")
def api_pod_start(pod_id: str) -> dict[str, Any]:
    return _demo_mgr.start_pod(pod_id, ROOT_DIR / DEFAULT_PODS_PATH)


@app.post("/api/pods/{pod_id}/stop")
def api_pod_stop(pod_id: str) -> dict[str, Any]:
    return _demo_mgr.stop_pod(pod_id)


def _okx_demo_signed_request(
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute a signed OKX Demo REST request (always locked to simulated trading)."""
    load_local_env(override=False)
    api_key = os.getenv("OKX_DEMO_API_KEY") or os.getenv("OKX_API_KEY")
    api_secret = os.getenv("OKX_DEMO_API_SECRET") or os.getenv("OKX_API_SECRET")
    api_passphrase = os.getenv("OKX_DEMO_API_PASSPHRASE") or os.getenv("OKX_API_PASSPHRASE")
    if not (api_key and api_secret and api_passphrase):
        raise HTTPException(status_code=400, detail="请先配置并保存 OKX 模拟盘 API 密钥。")

    proxy_url, _ = resolve_proxy_url()
    proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else None
    body_str = json.dumps(body, separators=(",", ":")) if body is not None else ""
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    prehash = f"{ts}{method.upper()}{path}{body_str}"
    sign = base64.b64encode(
        hmac.new(api_secret.encode("utf-8"), prehash.encode("utf-8"), hashlib.sha256).digest()
    ).decode("utf-8")
    headers = {
        "OK-ACCESS-KEY": api_key,
        "OK-ACCESS-SIGN": sign,
        "OK-ACCESS-TIMESTAMP": ts,
        "OK-ACCESS-PASSPHRASE": api_passphrase,
        "x-simulated-trading": "1",
        "Content-Type": "application/json",
        "User-Agent": "quant-workbench/1.0",
    }
    try:
        resp = _HTTP_SESSION.request(
            method.upper(),
            f"https://www.okx.com{path}",
            data=(body_str.encode("utf-8") if body_str else None),
            headers=headers,
            proxies=proxies,
            timeout=15,
        )
        return resp.json()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"OKX 模拟盘请求失败: {exc}") from exc


def _floor_qty_str(qty: float, lot_sz_str: str) -> tuple[Decimal, str]:
    """Floor contract qty down to OKX lotSz step and return (Decimal, plain string)."""
    step = Decimal(str(lot_sz_str or "0.01"))
    if step <= 0:
        step = Decimal("0.01")
    units = (Decimal(str(abs(qty))) / step).to_integral_value(rounding=ROUND_DOWN)
    floored = (units * step).quantize(step, rounding=ROUND_DOWN)
    text = format(floored.normalize(), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".") or "0"
    return floored, text


def _close_pod_sync(pod_id: str) -> dict[str, Any]:
    """Stop one pod, cancel its safe orders, close only its virtual qty on OKX Demo, and settle ledger."""
    cfg = load_pods_config(ROOT_DIR / DEFAULT_PODS_PATH, create_if_missing=True)
    pod = next((p for p in cfg.pods if p.pod_id == pod_id), None)
    if pod is None:
        raise HTTPException(status_code=404, detail=f"未找到独立仓: {pod_id}")

    was_running = bool(_demo_mgr.pod_status(pod_id).get("running"))
    if was_running:
        _demo_mgr.stop_pod(pod_id)

    warnings: list[str] = []
    canceled_orders = 0

    proc_pods = _demo_mgr.status().get("pods") or {}
    pod_insts = [f"{c.strip().upper()}-USDT-SWAP" for c in pod.coins if c.strip()]
    for inst_id in pod_insts:
        other_grid = any(
            p.pod_id != pod_id
            and p.strategy_id == "perp_trend_grid"
            and bool((proc_pods.get(p.pod_id) or {}).get("running"))
            and inst_id in [f"{c.strip().upper()}-USDT-SWAP" for c in p.coins if c.strip()]
            for p in cfg.pods
        )
        if other_grid:
            warnings.append(f"同合约 {inst_id} 仍有其他网格仓运行中，已跳过撤单以避免误撤。")
            continue
        if pod.strategy_id == "perp_trend_grid":
            pending_res = _okx_demo_signed_request("GET", f"/api/v5/trade/orders-pending?instId={inst_id}")
            for ord_item in pending_res.get("data") or []:
                ord_id = str(ord_item.get("ordId") or "")
                if not ord_id:
                    continue
                c_res = _okx_demo_signed_request(
                    "POST",
                    "/api/v5/trade/cancel-order",
                    {"instId": inst_id, "ordId": ord_id},
                )
                c_data = (c_res.get("data") or [{}])[0]
                if c_res.get("code") == "0" and c_data.get("sCode") == "0":
                    canceled_orders += 1

    stores: list[PodStateStore] = [PodStateStore(ROOT_DIR / pod_state_file(pod_id, DEFAULT_STATE_DIR))]
    legacy_path = ROOT_DIR / DEFAULT_STATE_PATH
    if legacy_path.exists():
        stores.append(PodStateStore(legacy_path))

    closed_positions: list[dict[str, Any]] = []
    for store in stores:
        all_rows = store.read_all()
        for key, raw in list(all_rows.items()):
            if not isinstance(raw, dict) or raw.get("pod_id") != pod_id:
                continue
            v_qty = float(raw.get("virtual_qty") or 0.0)
            if abs(v_qty) <= 1e-9:
                continue

            nautilus_inst = str(raw.get("instrument_id") or key.split("::", 1)[-1])
            inst_id = nautilus_inst.replace(".OKX", "")
            coin = inst_id.split("-")[0].upper()

            pos_res = _okx_demo_signed_request("GET", f"/api/v5/account/positions?instId={inst_id}")
            pos_rows = pos_res.get("data") or []
            okx_pos = 0.0
            actual_mgn_mode = pod.margin_mode
            for pr in pos_rows:
                p_val = float(pr.get("pos") or 0.0)
                if abs(p_val) > 1e-12:
                    okx_pos = p_val
                    actual_mgn_mode = str(pr.get("mgnMode") or pod.margin_mode)
                    break

            inst_res = _okx_demo_signed_request("GET", f"/api/v5/public/instruments?instType=SWAP&instId={inst_id}")
            inst_meta = (inst_res.get("data") or [{}])[0]
            lot_sz = str(inst_meta.get("lotSz") or "0.01")
            min_sz = str(inst_meta.get("minSz") or "0.01")
            ct_val = float(inst_meta.get("ctVal") or _OKX_SWAP_MULT.get(coin, 1.0))

            if okx_pos * v_qty > 0.0:
                exec_dec, sz_str = _floor_qty_str(min(abs(v_qty), abs(okx_pos)), lot_sz)
            else:
                exec_dec, sz_str = Decimal("0"), "0"

            st = store.load_or_init(pod_id, nautilus_inst, float(pod.initial_capital_usdt))
            if exec_dec >= Decimal(min_sz):
                side = "sell" if v_qty > 0.0 else "buy"
                cl_ord_id = "cls" + uuid.uuid4().hex[:20]
                order_res = _okx_demo_signed_request(
                    "POST",
                    "/api/v5/trade/order",
                    {
                        "instId": inst_id,
                        "tdMode": actual_mgn_mode,
                        "side": side,
                        "ordType": "market",
                        "sz": sz_str,
                        "reduceOnly": True,
                        "clOrdId": cl_ord_id,
                    },
                )
                o_data = (order_res.get("data") or [{}])[0]
                if order_res.get("code") != "0" or o_data.get("sCode") != "0":
                    raise HTTPException(
                        status_code=502,
                        detail=f"OKX 平仓下单失败 ({inst_id}): {o_data.get('sMsg') or order_res.get('msg') or o_data.get('sCode')}",
                    )
                ord_id = str(o_data.get("ordId") or "")
                od: dict[str, Any] = {}
                fill_px = 0.0
                for _ in range(4):
                    time.sleep(0.25)
                    q_res = _okx_demo_signed_request("GET", f"/api/v5/trade/order?instId={inst_id}&ordId={ord_id}")
                    od = (q_res.get("data") or [{}])[0]
                    if od.get("avgPx"):
                        fill_px = float(od["avgPx"])
                        break
                if fill_px <= 0.0:
                    tkr_res = _okx_demo_signed_request("GET", f"/api/v5/market/ticker?instId={inst_id}")
                    fill_px = float(((tkr_res.get("data") or [{}])[0]).get("last") or 0.0)

                entry_px = st.entry_price
                sign = 1.0 if v_qty > 0.0 else -1.0
                realized = (
                    sign * float(exec_dec) * ct_val * (fill_px - float(entry_px))
                    if entry_px is not None and fill_px > 0.0
                    else 0.0
                )
                fee_raw = float(od.get("fee") or 0.0)
                fee_usdt = -fee_raw if fee_raw < 0.0 else 0.0

                st.realized_pnl_usdt += realized
                st.total_fees_usdt += fee_usdt
                st.virtual_qty = 0.0
                st.entry_price = None
                st.extreme_price = None
                st.trades_count += 1
                if realized > 0.0:
                    st.wins_count += 1
                store.save(st)

                try:
                    FillsDB(ROOT_DIR / DEFAULT_FILLS_DB_PATH).record_fill(
                        {
                            "ts_utc": datetime.now(timezone.utc).isoformat(),
                            "ts_ns": time.time_ns(),
                            "pod_id": pod_id,
                            "pod_name": pod.name,
                            "coin": coin,
                            "instrument_id": nautilus_inst,
                            "strategy_id": pod.strategy_id,
                            "side": side.upper(),
                            "action": "MANUAL_CLOSE",
                            "reason": "工作台一键平仓",
                            "order_type": "MARKET",
                            "liquidity": "TAKER",
                            "qty": float(exec_dec),
                            "price": fill_px,
                            "notional_usdt": float(exec_dec) * ct_val * fill_px,
                            "fee_usdt": fee_usdt,
                            "realized_pnl_usdt": realized,
                            "net_pnl_usdt": realized - fee_usdt,
                            "pos_before": v_qty,
                            "pos_after": 0.0,
                            "entry_price_after": None,
                            "equity_after": st.equity_usdt(),
                            "venue_order_id": ord_id,
                            "trade_id": f"manual_{ord_id or int(time.time() * 1000)}",
                            "source": "manual_close",
                        }
                    )
                except Exception:
                    pass

                closed_positions.append(
                    {
                        "inst_id": inst_id,
                        "side": side,
                        "qty": float(exec_dec),
                        "fill_px": fill_px,
                        "realized_pnl_usdt": round(realized, 4),
                        "fee_usdt": round(fee_usdt, 4),
                        "ord_id": ord_id,
                        "exchange_already_flat": False,
                    }
                )
            else:
                st.virtual_qty = 0.0
                st.entry_price = None
                st.extreme_price = None
                store.save(st)
                warnings.append(f"{inst_id} OKX 净仓已无同向持仓 (okx_pos={okx_pos})，已同步清零本地账本。")
                closed_positions.append(
                    {
                        "inst_id": inst_id,
                        "side": "none",
                        "qty": 0.0,
                        "fill_px": 0.0,
                        "realized_pnl_usdt": 0.0,
                        "fee_usdt": 0.0,
                        "ord_id": "",
                        "exchange_already_flat": True,
                    }
                )

    parts: list[str] = []
    if was_running:
        parts.append("已停止策略")
    if canceled_orders > 0:
        parts.append(f"撤单 {canceled_orders} 笔")
    executed = [c for c in closed_positions if not c.get("exchange_already_flat")]
    if executed:
        pnl_sum = sum(float(c["realized_pnl_usdt"]) for c in executed)
        desc = "、".join(f"{c['inst_id']} {c['qty']}张 @ {c['fill_px']:.4g}" for c in executed)
        parts.append(f"市价平仓 {desc}（已实现 {pnl_sum:+.2f} U）")
    elif closed_positions:
        parts.append("已同步清零本地账本")
    elif not parts:
        parts.append("当前空仓，无需平仓")

    msg = f"独立仓 {pod_id}: " + "，".join(parts) + "。"
    return {
        "ok": True,
        "pod_id": pod_id,
        "stopped": was_running,
        "canceled_orders": canceled_orders,
        "closed_positions": closed_positions,
        "warnings": warnings,
        "message": msg,
        "snapshot": _pods_snapshot(),
    }


@app.post("/api/pods/{pod_id}/close")
async def api_pod_close(pod_id: str) -> dict[str, Any]:
    return await asyncio.to_thread(_close_pod_sync, pod_id)


_HTTP_SESSION = requests.Session()
_TICKER_CACHE: dict[str, Any] = {"ts": 0.0, "data": {}}
_TICKER_LOCK = threading.Lock()
_TZ_BJ = timezone(timedelta(hours=8))
_OKX_SWAP_MULT = {"BTC": 0.01, "ETH": 0.1, "SOL": 1.0}
_BAL_RE = re.compile(r"AccountBalance\(total=([0-9_.]+)\s+([A-Z]+),\s+locked=([0-9_.]+)\s+[A-Z]+,\s+free=([0-9_.]+)\s+[A-Z]+\)")
_BAR_CLOSE_RE = re.compile(
    r"\[(?:([^|\]]+)\|)?([A-Z0-9\-]+\.OKX)\]\s+BarClose\s+close=([0-9.]+)\s+\|\s+"
    r"DC=\[([0-9.]+),([0-9.]+)\]\s+\|\s+EMA=([0-9.]+)\s+\|\s+ER=([0-9.]+)\s+\|\s+"
    r"pos=([A-Z]+)\s+\|\s+eq=([0-9.]+)\s+\|\s+(.+)$"
)
_FLIP_BAR_CLOSE_RE = re.compile(
    r"\[(?:([^|\]]+)\|)?([A-Z0-9\-]+\.OKX)\]\s+BarClose\s+close=([0-9.]+)\s+\|\s+"
    r"EMA=([0-9.]+)\s+\|\s+body_atr=([0-9.]+)\s+\|\s+streak=([0-9]+)\s+\|\s+"
    r"pos=([A-Z]+)\s+\|\s+eq=([0-9.]+)\s+\|\s+(.+)$"
)
_GRID_BAR_CLOSE_RE = re.compile(
    r"\[(?:([^|\]]+)\|)?([A-Z0-9\-]+\.OKX)\]\s+BarClose\s+close=([0-9.]+)\s+\|\s+"
    r"EMA=([0-9.]+)\s+\|\s+ER=([0-9.]+)\s+\|\s+step=([0-9.]+)%\s+\|\s+"
    r"grid=([A-Z]+)\((\d+)/(\d+)\)\s+\|\s+pos=([A-Z]+)\s+\|\s+eq=([0-9.]+)\s+\|\s+(.+)$"
)
_TS_PREFIX_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.\d+)?Z\s+\[([A-Z]+)\]\s+([^:]+):\s+(.*)$")


def _fetch_okx_swap_tickers(coins: list[str]) -> dict[str, dict[str, float]]:
    """Fetch public OKX SWAP tickers in one batch HTTP call with 2s cache."""
    now = time.time()
    wanted_coins = {c.upper() for c in coins if c.strip()}
    with _TICKER_LOCK:
        cached = dict(_TICKER_CACHE["data"])
        if now - float(_TICKER_CACHE["ts"]) < 2.0 and wanted_coins.issubset(cached):
            return {c: cached[c] for c in wanted_coins if c in cached}

    proxy, _ = resolve_proxy_url()
    proxies = {"http": proxy, "https": proxy} if proxy else None
    wanted_insts = {f"{c}-USDT-SWAP": c for c in wanted_coins}
    out: dict[str, dict[str, float]] = {}
    try:
        r = _HTTP_SESSION.get(
            "https://www.okx.com/api/v5/market/tickers",
            params={"instType": "SWAP"},
            proxies=proxies,
            timeout=3.5,
        )
        if r.status_code == 200:
            for row in r.json().get("data") or []:
                inst_id = row.get("instId")
                coin = wanted_insts.get(inst_id)
                if not coin:
                    continue
                last_px = float(row.get("last") or 0.0)
                open_24h = float(row.get("open24h") or 0.0)
                high_24h = float(row.get("high24h") or 0.0)
                low_24h = float(row.get("low24h") or 0.0)
                chg_pct = ((last_px / open_24h - 1.0) * 100.0) if open_24h > 0 else 0.0
                out[coin] = {
                    "last": last_px,
                    "open_24h": open_24h,
                    "high_24h": high_24h,
                    "low_24h": low_24h,
                    "change_24h_pct": round(chg_pct, 2),
                }
    except Exception:
        pass

    if out:
        with _TICKER_LOCK:
            merged = dict(_TICKER_CACHE["data"])
            merged.update(out)
            _TICKER_CACHE["ts"] = now
            _TICKER_CACHE["data"] = merged
        return out
    with _TICKER_LOCK:
        return {c: _TICKER_CACHE["data"][c] for c in wanted_coins if c in _TICKER_CACHE["data"]}


def _utc_str_to_bj(ts_iso: str) -> str:
    try:
        dt = datetime.strptime(ts_iso, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
        return dt.astimezone(_TZ_BJ).strftime("%m-%d %H:%M:%S")
    except Exception:
        return ts_iso


def _tail_file_lines(path: Path, max_bytes: int = 2_500_000, max_lines: int = 4500) -> list[str]:
    """Read only the trailing bytes of a log file so multi-hour history stays bounded and fast."""
    try:
        with path.open("rb") as f:
            f.seek(0, 2)
            size = f.tell()
            if size > max_bytes:
                f.seek(size - max_bytes)
                f.readline()  # discard partial first line after mid-file seek
            else:
                f.seek(0)
            chunk = f.read()
        return chunk.decode("utf-8", errors="replace").splitlines()[-max_lines:]
    except OSError:
        return []


def _collect_console_lines() -> list[tuple[str, str]]:
    """Collect recent cleaned log lines across per-pod console logs and legacy console log."""
    collected: list[tuple[str, str]] = []
    seen_files: set[Path] = set()

    if LOGS_DIR.exists():
        for lp in sorted(LOGS_DIR.glob("pod_*_console.log")):
            seen_files.add(lp.resolve())
            pod_hint = lp.stem.removeprefix("pod_").removesuffix("_console")
            for l in _tail_file_lines(lp):
                collected.append((pod_hint, _ANSI_RE.sub("", l)))

    if CONSOLE_LOG_PATH.exists() and CONSOLE_LOG_PATH.resolve() not in seen_files:
        for l in _tail_file_lines(CONSOLE_LOG_PATH):
            collected.append(("", _ANSI_RE.sub("", l)))

    return collected


def _parse_console_telemetry(
    pod_tf_map: dict[str, str] | None = None,
) -> tuple[dict[str, dict[str, float]], list[dict[str, str]], dict[str, dict[str, Any]]]:
    """Parse latest OKX balances, chronological structured events, and latest BarClose snapshots."""
    tagged_lines = _collect_console_lines()
    tf_map = pod_tf_map or {}

    balances: dict[str, dict[str, float]] = {}
    latest_bal_ts = ""
    raw_events: list[dict[str, str]] = []
    seen_event_keys: set[tuple[str, str, str]] = set()
    latest_bar_eval: dict[str, dict[str, Any]] = {}
    latest_bar_ts: dict[str, str] = {}
    seen_port_warn = False

    for pod_hint, line in tagged_lines:
        m_ts = _TS_PREFIX_RE.match(line)
        if not m_ts:
            if line.startswith("[SYSTEM]"):
                ts_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
                title = line.replace("[SYSTEM]", "").strip()
                k = (ts_iso, "SYSTEM", title)
                if k not in seen_event_keys:
                    seen_event_keys.add(k)
                    raw_events.append(
                        {
                            "_ts": ts_iso,
                            "ts_bj": _utc_str_to_bj(ts_iso),
                            "level": "INFO",
                            "tag": "SYSTEM",
                            "title": title,
                            "detail": "",
                        }
                    )
            continue

        ts_iso = m_ts.group(1)
        lvl = m_ts.group(2)
        src = m_ts.group(3)
        msg = m_ts.group(4)

        if "Updated AccountState(" in line:
            if ts_iso >= latest_bal_ts:
                latest_bal_ts = ts_iso
                for m_bal in _BAL_RE.finditer(line):
                    tot = float(m_bal.group(1).replace("_", ""))
                    ccy = m_bal.group(2)
                    locked = float(m_bal.group(3).replace("_", ""))
                    free = float(m_bal.group(4).replace("_", ""))
                    balances[ccy] = {"total": tot, "locked": locked, "free": free}
            continue

        if "code='64010'" in msg:
            if seen_port_warn:
                continue
            seen_port_warn = True
            k = (ts_iso, "OKX", "64010")
            if k not in seen_event_keys:
                seen_event_keys.add(k)
                raw_events.append(
                    {
                        "_ts": ts_iso,
                        "ts_bj": _utc_str_to_bj(ts_iso),
                        "level": "WARN",
                        "tag": "OKX",
                        "title": "OKX WebSocket 8443 端口迁移提醒（不影响运行）",
                        "detail": "NautilusTrader 默认使用 8443 端口，当前连接正常。",
                    }
                )
            continue

        def _push_event(level: str, tag: str, title: str, detail: str) -> None:
            k = (ts_iso, tag, title)
            if k in seen_event_keys:
                return
            seen_event_keys.add(k)
            raw_events.append(
                {
                    "_ts": ts_iso,
                    "ts_bj": _utc_str_to_bj(ts_iso),
                    "level": level,
                    "tag": tag,
                    "title": title,
                    "detail": detail,
                }
            )

        m_bc = _BAR_CLOSE_RE.search(msg)
        if m_bc:
            pod_id, inst_id = m_bc.group(1) or pod_hint, m_bc.group(2)
            bar_info = {
                "ts_bj": _utc_str_to_bj(ts_iso),
                "pod_id": pod_id,
                "instrument_id": inst_id,
                "close": float(m_bc.group(3)),
                "dc_lower": float(m_bc.group(4)),
                "dc_upper": float(m_bc.group(5)),
                "ema": float(m_bc.group(6)),
                "er": float(m_bc.group(7)),
                "pos": m_bc.group(8),
                "eq": float(m_bc.group(9)),
                "action": m_bc.group(10).strip(),
            }
            for k_eval in ([f"{pod_id}::{inst_id}"] if pod_id else []) + [inst_id]:
                if ts_iso >= latest_bar_ts.get(k_eval, ""):
                    latest_bar_ts[k_eval] = ts_iso
                    latest_bar_eval[k_eval] = bar_info
            tf_label = tf_map.get(pod_id, "")
            ev_tag = f"{tf_label}判定" if tf_label else "收线判定"
            _push_event(
                "SIGNAL" if not bar_info["action"].startswith("HOLD") else "INFO",
                ev_tag,
                f"{pod_id or inst_id} 收盘 {bar_info['close']:.2f} → {bar_info['action']}",
                f"DC=[{bar_info['dc_lower']:.2f}, {bar_info['dc_upper']:.2f}] | EMA={bar_info['ema']:.2f} | ER={bar_info['er']:.3f}",
            )
            continue

        m_flip = _FLIP_BAR_CLOSE_RE.search(msg)
        if m_flip:
            pod_id, inst_id = m_flip.group(1) or pod_hint, m_flip.group(2)
            ema_v = float(m_flip.group(4))
            body_atr_v = float(m_flip.group(5))
            streak_v = int(m_flip.group(6))
            bar_info = {
                "ts_bj": _utc_str_to_bj(ts_iso),
                "pod_id": pod_id,
                "instrument_id": inst_id,
                "close": float(m_flip.group(3)),
                "ema": ema_v,
                "body_atr": body_atr_v,
                "streak": streak_v,
                "summary": f"EMA={ema_v:.2f} · 实体={body_atr_v:.2f}ATR",
                "pos": m_flip.group(7),
                "eq": float(m_flip.group(8)),
                "action": m_flip.group(9).strip(),
            }
            for k_eval in ([f"{pod_id}::{inst_id}"] if pod_id else []) + [inst_id]:
                if ts_iso >= latest_bar_ts.get(k_eval, ""):
                    latest_bar_ts[k_eval] = ts_iso
                    latest_bar_eval[k_eval] = bar_info
            tf_label = tf_map.get(pod_id, "")
            ev_tag = f"{tf_label}判定" if tf_label else "收线判定"
            _push_event(
                "SIGNAL" if not bar_info["action"].startswith("HOLD") else "INFO",
                ev_tag,
                f"{pod_id or inst_id} 收盘 {bar_info['close']:.2f} → {bar_info['action']}",
                f"EMA={ema_v:.2f} | 实体={body_atr_v:.2f}ATR | 连根={streak_v}",
            )
            continue

        m_grid = _GRID_BAR_CLOSE_RE.search(msg)
        if m_grid:
            pod_id, inst_id = m_grid.group(1) or pod_hint, m_grid.group(2)
            ema_v = float(m_grid.group(4))
            er_v = float(m_grid.group(5))
            step_pct = float(m_grid.group(6))
            dir_str = m_grid.group(7)
            filled_n = int(m_grid.group(8))
            total_n = int(m_grid.group(9))
            bar_info = {
                "ts_bj": _utc_str_to_bj(ts_iso),
                "pod_id": pod_id,
                "instrument_id": inst_id,
                "close": float(m_grid.group(3)),
                "ema": ema_v,
                "er": er_v,
                "step_pct": step_pct,
                "summary": f"{dir_str} {filled_n}/{total_n}格 · step={step_pct:.2f}%",
                "pos": m_grid.group(10),
                "eq": float(m_grid.group(11)),
                "action": m_grid.group(12).strip(),
            }
            for k_eval in ([f"{pod_id}::{inst_id}"] if pod_id else []) + [inst_id]:
                if ts_iso >= latest_bar_ts.get(k_eval, ""):
                    latest_bar_ts[k_eval] = ts_iso
                    latest_bar_eval[k_eval] = bar_info
            tf_label = tf_map.get(pod_id, "")
            ev_tag = f"{tf_label}判定" if tf_label else "收线判定"
            _push_event(
                "SIGNAL" if not bar_info["action"].startswith("HOLD") else "INFO",
                ev_tag,
                f"{pod_id or inst_id} 收盘 {bar_info['close']:.2f} → {bar_info['action']}",
                f"网格 {dir_str} {filled_n}/{total_n} 格 | 间距={step_pct:.2f}% | EMA={ema_v:.2f} | ER={er_v:.3f}",
            )
            continue

        if "Fill " in msg and "pod_qty=" in msg:
            _push_event("FILL", "成交", msg, src)
        elif "Grid entry filled" in msg or "Grid TP filled" in msg:
            _push_event("FILL", "网格", msg, src)
        elif "Grid initialized:" in msg or "Grid reset" in msg:
            _push_event("SIGNAL", "网格", msg, src)
        elif "Submitting " in msg or "trailing stop triggered" in msg or "TP/SL triggered" in msg:
            _push_event("SIGNAL", "下单", msg, src)
        elif "OrderRejected(" in msg or "OrderDenied(" in msg or "OrderRejected:" in msg or "OrderDenied:" in msg:
            _push_event("ERROR", "拒单", msg, src)
        elif "Cannot open NETTING position" in msg and "from reduce-only fill" in msg:
            continue
        elif "Daily loss limit hit" in msg or lvl == "ERROR":
            _push_event("ERROR", "告警", msg, src)
        elif "Historical warmup finished" in msg:
            _push_event("INFO", "预热", msg, "")
        elif "Reconciliation for OKX succeeded" in msg:
            label = f"OKX 账户与持仓对账完成 ({pod_hint})" if pod_hint else "OKX 账户与持仓对账完成"
            _push_event("INFO", "对账", label, "")
        elif "Pod ledger ready:" in msg:
            _push_event("INFO", "账本", msg, "")
        elif "启动独立仓节点" in msg or "进程已退出" in msg:
            _push_event("INFO", "节点", msg, src)

    raw_events.sort(key=lambda e: e["_ts"], reverse=True)
    cleaned_events = [{k: v for k, v in e.items() if k != "_ts"} for e in raw_events[:50]]
    return balances, cleaned_events, latest_bar_eval


@app.get("/api/desk/overview")
async def api_desk_overview() -> dict[str, Any]:
    cfg = load_pods_config(ROOT_DIR / DEFAULT_PODS_PATH, create_if_missing=True)
    ledger = read_all_pod_ledgers(ROOT_DIR / DEFAULT_STATE_DIR)
    node_status = _demo_mgr.status()
    pods_proc_map = node_status.get("pods") or {}

    all_coins = [c for p in cfg.pods for c in p.coins]
    pod_tf_map = {p.pod_id: p.timeframe for p in cfg.pods}
    tickers = await asyncio.to_thread(_fetch_okx_swap_tickers, all_coins)
    balances, events, latest_bar_eval = _parse_console_telemetry(pod_tf_map)
    fill_counts = FillsDB(ROOT_DIR / DEFAULT_FILLS_DB_PATH).count_by_pod()

    pod_rows: list[dict[str, Any]] = []
    total_initial = 0.0
    total_equity = 0.0
    total_realized = 0.0
    total_unrealized = 0.0
    active_positions = 0
    running_pods = 0

    for p in cfg.pods:
        p_proc = pods_proc_map.get(p.pod_id) or {
            "pod_id": p.pod_id,
            "running": False,
            "pid": None,
            "started_at": None,
            "exit_code": None,
        }
        is_running = bool(p_proc.get("running"))
        if is_running:
            running_pods += 1

        per_coin_init = p.initial_capital_usdt / max(1, len(p.coins))
        for coin in p.coins:
            inst_id = f"{coin}-USDT-SWAP.OKX"
            l_key = f"{p.pod_id}::{inst_id}"
            st = ledger.get(l_key) or {}
            init_cap = float(st.get("initial_capital_usdt", per_coin_init))
            realized = float(st.get("realized_pnl_usdt", 0.0))
            fees = float(st.get("total_fees_usdt", 0.0))
            v_qty = float(st.get("virtual_qty", 0.0))
            entry_px = st.get("entry_price")
            trades_cnt = int(st.get("trades_count", 0))
            wins_cnt = int(st.get("wins_count", 0))

            tk = tickers.get(coin) or {}
            mark_px = tk.get("last")
            mult = _OKX_SWAP_MULT.get(coin, 1.0)
            unrealized = 0.0
            if abs(v_qty) > 1e-12 and entry_px is not None and mark_px is not None:
                unrealized = v_qty * mult * (float(mark_px) - float(entry_px))
                active_positions += 1

            eq_now = init_cap + realized - fees + unrealized
            ret_pct = ((eq_now / init_cap - 1.0) * 100.0) if init_cap > 0 else 0.0
            side = "LONG" if v_qty > 1e-12 else ("SHORT" if v_qty < -1e-12 else "FLAT")

            if p.enabled or is_running:
                total_initial += init_cap
                total_equity += eq_now
                total_realized += realized - fees
                total_unrealized += unrealized

            bar_eval = latest_bar_eval.get(l_key)
            pod_rows.append(
                {
                    "pod_id": p.pod_id,
                    "name": p.name,
                    "enabled": p.enabled,
                    "running": is_running,
                    "pid": p_proc.get("pid"),
                    "started_at": p_proc.get("started_at"),
                    "exit_code": p_proc.get("exit_code"),
                    "coin": coin,
                    "instrument_id": inst_id,
                    "strategy_id": p.strategy_id,
                    "timeframe": p.timeframe,
                    "margin_mode": p.margin_mode,
                    "leverage": p.leverage,
                    "side": side,
                    "virtual_qty": round(v_qty, 4),
                    "entry_price": round(float(entry_px), 4) if entry_px is not None else None,
                    "mark_price": round(float(mark_px), 4) if mark_px is not None else None,
                    "change_24h_pct": tk.get("change_24h_pct"),
                    "initial_usdt": round(init_cap, 2),
                    "equity_usdt": round(eq_now, 2),
                    "return_pct": round(ret_pct, 2),
                    "realized_net_usdt": round(realized - fees, 2),
                    "unrealized_usdt": round(unrealized, 2),
                    "trades": trades_cnt,
                    "win_rate_pct": round(wins_cnt / trades_cnt * 100.0, 1) if trades_cnt else None,
                    "fill_count": int((fill_counts.get(p.pod_id) or {}).get("fill_count", 0)),
                    "latest_eval": bar_eval,
                }
            )

    running_ids = {pid for pid, s in pods_proc_map.items() if s.get("running")}
    return {
        "node_status": node_status,
        "warnings": detect_pod_conflicts(cfg, running_pod_ids=running_ids),
        "summary": {
            "enabled_pods": len(cfg.enabled_pods()),
            "running_pods": running_pods,
            "total_pods": len(cfg.pods),
            "active_positions": active_positions,
            "total_budget_usdt": round(cfg.total_budget_usdt, 2),
            "remaining_budget_usdt": round(max(0.0, cfg.total_budget_usdt - total_initial), 2),
            "total_initial_usdt": round(total_initial, 2),
            "total_equity_usdt": round(total_equity, 2),
            "total_pnl_usdt": round(total_equity - total_initial, 2),
            "total_return_pct": round(((total_equity / total_initial - 1.0) * 100.0), 2) if total_initial > 0 else 0.0,
            "total_unrealized_usdt": round(total_unrealized, 2),
            "okx_usdt_free": round(balances.get("USDT", {}).get("free", 0.0), 2) if "USDT" in balances else None,
        },
        "pods": pod_rows,
        "tickers": tickers,
        "events": events,
    }


@app.get("/api/desk/fills")
def api_desk_fills(
    pod_id: str | None = None,
    category: str = "all",
    limit: int = 80,
    offset: int = 0,
) -> dict[str, Any]:
    cfg = load_pods_config(ROOT_DIR / DEFAULT_PODS_PATH, create_if_missing=True)
    pod_meta_map = {
        p.pod_id: {
            "pod_id": p.pod_id,
            "name": p.name,
            "coin": p.coins[0] if p.coins else "",
            "strategy_id": p.strategy_id,
            "timeframe": p.timeframe,
            "initial_capital_usdt": float(p.initial_capital_usdt),
        }
        for p in cfg.pods
    }
    clean_pod_id = pod_id.strip() if pod_id and pod_id.strip() else None
    init_cap = (
        pod_meta_map[clean_pod_id]["initial_capital_usdt"]
        if clean_pod_id and clean_pod_id in pod_meta_map
        else None
    )
    res = FillsDB(ROOT_DIR / DEFAULT_FILLS_DB_PATH).query_fills(
        pod_id=clean_pod_id,
        category=category.strip().lower() if category else "all",
        limit=limit,
        offset=offset,
        initial_capital_usdt=init_cap,
    )
    for f in res.get("fills", []):
        meta = pod_meta_map.get(f.get("pod_id", ""))
        if meta:
            if not f.get("pod_name"):
                f["pod_name"] = meta["name"]
            if not f.get("strategy_id"):
                f["strategy_id"] = meta["strategy_id"]
    return {
        "ok": True,
        **res,
        "pods_meta": list(pod_meta_map.values()),
    }


@app.post("/api/desk/fills/backfill")
def api_desk_fills_backfill() -> dict[str, Any]:
    cfg = load_pods_config(ROOT_DIR / DEFAULT_PODS_PATH, create_if_missing=True)
    stats = backfill_fills_from_logs(
        LOGS_DIR,
        cfg,
        ROOT_DIR / DEFAULT_FILLS_DB_PATH,
    )
    return {"ok": True, **stats}


def main() -> None:
    load_local_env(override=False)
    host = os.getenv("QUANT_LAB_HOST", "127.0.0.1").strip() or "127.0.0.1"
    port = int(os.getenv("QUANT_LAB_PORT", "8001"))
    reload_enabled = os.getenv("QUANT_LAB_RELOAD", "1").strip().lower() not in ("0", "false", "no")
    if host not in ("127.0.0.1", "localhost", "::1") and not _get_auth_config()[1]:
        print(
            "[WARNING] QUANT_LAB_HOST is exposed beyond localhost without QUANT_LAB_AUTH_PASS set. "
            "Set QUANT_LAB_AUTH_PASS in .env to require login before exposing to LAN/public.",
            file=sys.stderr,
        )
    uvicorn.run(
        "app:app",
        host=host,
        port=port,
        log_level="info",
        reload=reload_enabled,
        reload_dirs=[str(ROOT_DIR)] if reload_enabled else None,
        reload_includes=["*.py"] if reload_enabled else None,
        reload_excludes=(
            [
                "state/*",
                "logs/*",
                "data/*",
                "output/*",
                ".venv/*",
                "*.json",
                "*.csv",
                "*.log",
            ]
            if reload_enabled
            else None
        ),
    )


if __name__ == "__main__":
    main()
