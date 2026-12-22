"""Shared backend runtime state, auth session helpers, and per-tenant process supervision."""

from __future__ import annotations

import base64
import ctypes
from dataclasses import asdict
from datetime import datetime
from datetime import timezone
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from typing import Any

from fastapi import Depends
from fastapi import HTTPException
from fastapi import Request
from fastapi import Response
import pandas as pd
import requests

from config_store import load_local_env
from config_store import read_env_file
from config_store import resolve_proxy_url
from fills_db import DEFAULT_FILLS_DB_PATH
from fills_db import FillsDB
from pods_store import DEFAULT_STATE_DIR
from pods_store import PodConfig
from pods_store import PodStateStore
from pods_store import detect_pod_conflicts
from pods_store import load_pods_config
from pods_store import pod_state_file
from pods_store import read_all_pod_ledgers
from pods_store import save_pods_config
from scripts.download_perp_and_funding import ensure_backtest_data
from scripts.demo_gate import gate, ensure_free
from strategies.registry import STRATEGY_REGISTRY
from strategies_store import CustomStrategiesDB
from users_store import TenantWorkspace
from users_store import UserRecord
from users_store import UsersDB
from users_store import normalize_allowed_coins
from users_store import resolve_tenant_workspace

ROOT_DIR = Path(__file__).resolve().parent.parent
UI_PATH = ROOT_DIR / "ui" / "index.html"
OUTPUT_DIR = ROOT_DIR / "output"
LOGS_DIR = ROOT_DIR / "logs"
CONSOLE_LOG_PATH = LOGS_DIR / "okx_demo_console.log"
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
OKX_SWAP_MULT = {"BTC": 0.01, "ETH": 0.1, "SOL": 1.0}

read_env_fn = read_env_file
users_db = UsersDB(ROOT_DIR / DEFAULT_FILLS_DB_PATH)
strategies_db = CustomStrategiesDB(ROOT_DIR / DEFAULT_FILLS_DB_PATH)

AUTH_COOKIE_NAME = "quant_lab_session"
AUTH_TTL_SECONDS = 7 * 24 * 3600
AUTH_RATE_WINDOW = 300
AUTH_RATE_MAX_FAILS = 10
REG_RATE_WINDOW = 3600
REG_RATE_MAX_ATTEMPTS = 20

AUTH_FAIL_LOCK = threading.Lock()
AUTH_FAILURES: dict[str, list[float]] = {}
REG_RATE_LOCK = threading.Lock()
REGISTER_ATTEMPTS: dict[str, list[float]] = {}

PUBLIC_AUTH_PATHS = frozenset(
    {
        "/api/auth/status",
        "/api/auth/login",
        "/api/auth/register",
        "/api/auth/logout",
    }
)

PROC_MGRS_LOCK = threading.Lock()
PROC_MGRS: dict[int, DemoProcessManager] = {}
BACKTEST_DATA_LOCK = threading.Lock()
_OKX_HTTP_SESSION = requests.Session()
_OKX_CAP_LOCK = threading.Lock()
_OKX_CAP_CACHE: dict[int, tuple[float, dict[str, Any]]] = {}
_OKX_CAP_TTL_SECS = 300.0
_SWAP_CT_VAL_MAP: dict[str, float] = dict(OKX_SWAP_MULT)
_DEFAULT_CAP_INSTRUMENTS: list[dict[str, Any]] = [
    {"coin": "BTC", "inst_id": "BTC-USDT-SWAP", "ct_val": 0.01, "min_sz": "0.01", "lot_sz": "0.01", "max_lever": 100, "vol_24h_usdt": 0.0},
    {"coin": "ETH", "inst_id": "ETH-USDT-SWAP", "ct_val": 0.1, "min_sz": "0.01", "lot_sz": "0.01", "max_lever": 100, "vol_24h_usdt": 0.0},
    {"coin": "SOL", "inst_id": "SOL-USDT-SWAP", "ct_val": 1.0, "min_sz": "0.01", "lot_sz": "0.01", "max_lever": 50, "vol_24h_usdt": 0.0},
]


def init_runtime() -> None:
    """Load local .env, initialize SQLite stores, and migrate legacy admin if configured."""
    load_local_env(override=False)
    FillsDB(ROOT_DIR / DEFAULT_FILLS_DB_PATH).init_db()
    users_db.init_db()
    users_db.bootstrap_legacy_admin(read_env_fn())
    strategies_db.init_db()


def get_session_secret() -> str:
    env_data = read_env_fn()
    env_secret = (os.getenv("QUANT_LAB_AUTH_SECRET") or env_data.get("QUANT_LAB_AUTH_SECRET") or "").strip()
    return users_db.get_or_create_session_secret(env_secret)


def make_session_token(user: UserRecord, secret: str, expires_at: int) -> str:
    payload_raw = f"{int(user.id)}:{user.username}:{expires_at}".encode("utf-8")
    payload_b64 = base64.urlsafe_b64encode(payload_raw).decode("ascii").rstrip("=")
    sig = hmac.new(secret.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{payload_b64}.{sig}"


def verify_session_token(token: str, secret: str) -> UserRecord | None:
    if not token or "." not in token or not secret:
        return None
    payload_b64, sig = token.split(".", 1)
    expected_sig = hmac.new(secret.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        return None
    try:
        padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
        id_part, user_part, exp_part = decoded.rsplit(":", 2)
        user_id = int(id_part)
        expires_at = int(exp_part)
    except Exception:
        return None
    if int(time.time()) >= expires_at:
        return None
    user = users_db.get_user_by_id(user_id)
    if user is None or not user.is_active:
        return None
    if not hmac.compare_digest(user.username, user_part):
        return None
    return user


def resolve_request_user(request: Request) -> UserRecord | None:
    token = request.cookies.get(AUTH_COOKIE_NAME, "")
    if not token:
        return None
    return verify_session_token(token, get_session_secret())


def set_session_cookie(response: Response, request: Request, user: UserRecord) -> None:
    expires_at = int(time.time()) + AUTH_TTL_SECONDS
    token = make_session_token(user, get_session_secret(), expires_at)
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


def current_user(request: Request) -> UserRecord:
    user = getattr(request.state, "user", None)
    if user is None:
        user = resolve_request_user(request)
    if user is None:
        raise HTTPException(status_code=401, detail="未登录或会话已过期，请先登录")
    return user


def require_admin(user: UserRecord = Depends(current_user)) -> UserRecord:
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可执行此操作")
    return user


def tenant_ws(user: UserRecord) -> TenantWorkspace:
    return resolve_tenant_workspace(ROOT_DIR, user)


def client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "").strip()
    if fwd:
        first = fwd.split(",", 1)[0].strip()
        if first:
            return first
    return request.client.host if request.client else "unknown"


def safe_pod_slug(pod_id: str) -> str:
    return "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in pod_id.strip()) or "pod"


def is_pid_alive(pid: int | None) -> bool:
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


def terminate_pid_tree(pid: int) -> None:
    """Gracefully terminate a detached process tree, falling back to force kill if needed."""
    if not is_pid_alive(pid):
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T"], capture_output=True, timeout=6)
        deadline = time.time() + 3.0
        while time.time() < deadline:
            if not is_pid_alive(pid):
                return
            time.sleep(0.2)
        if is_pid_alive(pid):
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
        if not is_pid_alive(pid):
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


def invalidate_okx_capabilities_cache(user_id: int) -> None:
    """Clear cached OKX account capabilities & instruments for one user."""
    with _OKX_CAP_LOCK:
        _OKX_CAP_CACHE.pop(int(user_id), None)


def get_swap_ct_val(coin: str) -> float:
    """Return latest known OKX USDT-SWAP contract multiplier (ctVal) for ``coin``."""
    clean = (coin or "").strip().upper()
    with _OKX_CAP_LOCK:
        if clean in _SWAP_CT_VAL_MAP:
            return float(_SWAP_CT_VAL_MAP[clean])
    return float(OKX_SWAP_MULT.get(clean, 1.0))


def okx_demo_signed_request(
    user_id: int,
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """Execute a signed OKX Demo REST request (locked to simulated trading)."""
    raw_creds = users_db.get_raw_credentials(user_id)
    return signed_demo(raw_creds,method,path,body,timeout)


def signed_demo(raw_creds,method,path,body=None,timeout=10.0):
    api_key = raw_creds["api_key"]
    api_secret = raw_creds["api_secret"]
    api_passphrase = raw_creds["api_passphrase"]
    if not (api_key and api_secret and api_passphrase):
        raise HTTPException(status_code=400, detail="请先配置并保存您的 OKX 模拟盘 API 密钥。")

    proxy_url = raw_creds["proxy_url"] or resolve_proxy_url()[0]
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
        resp = _OKX_HTTP_SESSION.request(
            method.upper(),
            f"https://www.okx.com{path}",
            data=(body_str.encode("utf-8") if body_str else None),
            headers=headers,
            proxies=proxies,
            allow_redirects=False,
            timeout=timeout,
        )
        return resp.json()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"OKX 模拟盘请求失败: {exc}") from exc


def confirmed_position(user_id: int, inst_id: str, mode: str) -> tuple[float, str]:
    result = okx_demo_signed_request(user_id, "GET", f"/api/v5/account/positions?instId={inst_id}")
    if result.get("code") != "0" or not isinstance(result.get("data"), list):
        raise HTTPException(502, "查询持仓失败，请对账")
    positions = []
    for row in result["data"]:
        if row.get("instId") != inst_id or row.get("posSide", "net") != "net":
            raise HTTPException(409, "持仓标识或方向模式异常，请对账")
        try:
            qty = float(row["pos"])
            if not math.isfinite(qty):
                raise ValueError
        except (KeyError, TypeError, ValueError) as exc:
            raise HTTPException(502, "无效的持仓数量") from exc
        if qty:
            positions.append((qty, row.get("mgnMode") or mode))
    if len(positions) > 1:
        raise HTTPException(409, "检测到多条持仓，请对账")
    return positions[0] if positions else (0.0, mode)


def fetch_okx_account_capabilities(user_id: int, force_refresh: bool = False) -> dict[str, Any]:
    """Fetch Key-specific OKX account config & permitted live USDT-SWAP instruments (5m cached)."""
    uid = int(user_id)
    now = time.time()
    if not force_refresh:
        with _OKX_CAP_LOCK:
            cached = _OKX_CAP_CACHE.get(uid)
            if cached and (now - cached[0]) < _OKX_CAP_TTL_SECS:
                return dict(cached[1])

    raw_creds = users_db.get_raw_credentials(uid)
    allowed_list = normalize_allowed_coins(raw_creds.get("allowed_coins", ""))
    allowed_set = set(allowed_list)
    default_insts = (
        [x for x in _DEFAULT_CAP_INSTRUMENTS if x["coin"] in allowed_set]
        if allowed_set
        else list(_DEFAULT_CAP_INSTRUMENTS)
    )
    if not (raw_creds["api_key"] and raw_creds["api_secret"] and raw_creds["api_passphrase"]):
        return {
            "configured": False,
            "source": "default",
            "acct_lv": "",
            "acct_lv_label": "未配置密钥",
            "pos_mode": "",
            "pos_mode_label": "未知",
            "perm": "",
            "can_trade_swap": False,
            "allowed_coins": allowed_list,
            "total_okx_instruments": len(default_insts),
            "warning": "请先在系统设置中配置 OKX API 密钥，即可同步账户可交易币种。",
            "instruments": default_insts,
        }

    acct_lv_map = {
        "1": "现货模式",
        "2": "单币种保证金",
        "3": "跨币种保证金",
        "4": "组合保证金",
    }
    pos_mode_map = {
        "net_mode": "单向持仓",
        "long_short_mode": "双向持仓",
    }

    try:
        cfg_res = okx_demo_signed_request(uid, "GET", "/api/v5/account/config", timeout=10.0)
        if str(cfg_res.get("code")) != "0":
            raise ValueError(cfg_res.get("msg") or f"account/config code={cfg_res.get('code')}")
        cfg_row = (cfg_res.get("data") or [{}])[0]
        acct_lv = str(cfg_row.get("acctLv") or "")
        pos_mode = str(cfg_row.get("posMode") or "")
        perm = str(cfg_row.get("perm") or "")

        inst_res = okx_demo_signed_request(
            uid, "GET", "/api/v5/account/instruments?instType=SWAP", timeout=12.0
        )
        if str(inst_res.get("code")) != "0":
            raise ValueError(inst_res.get("msg") or f"account/instruments code={inst_res.get('code')}")

        # Best-effort public tickers to rank coins by 24h USDT volume
        vol_map: dict[str, float] = {}
        try:
            proxy_url = raw_creds["proxy_url"] or resolve_proxy_url()[0]
            proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else None
            tk_r = _OKX_HTTP_SESSION.get(
                "https://www.okx.com/api/v5/market/tickers",
                params={"instType": "SWAP"},
                proxies=proxies,
                timeout=4.5,
            )
            if tk_r.status_code == 200:
                for trow in tk_r.json().get("data") or []:
                    tid = str(trow.get("instId") or "")
                    if not tid.endswith("-USDT-SWAP"):
                        continue
                    last_px = float(trow.get("last") or 0.0)
                    vol_ccy = float(trow.get("volCcy24h") or 0.0)
                    if vol_ccy > 0 and last_px > 0:
                        vol_map[tid] = vol_ccy * last_px
        except Exception:
            pass

        instruments: list[dict[str, Any]] = []
        new_ct_map: dict[str, float] = {}
        for row in inst_res.get("data") or []:
            inst_id = str(row.get("instId") or "")
            if (
                str(row.get("state") or "") != "live"
                or str(row.get("settleCcy") or "") != "USDT"
                or str(row.get("ctType") or "linear") != "linear"
                or not inst_id.endswith("-USDT-SWAP")
            ):
                continue
            coin = inst_id[:-10].upper()
            try:
                ct_val = float(row.get("ctVal") or 1.0)
            except (TypeError, ValueError):
                ct_val = 1.0
            try:
                max_lever = int(float(row.get("lever") or 50))
            except (TypeError, ValueError):
                max_lever = 50
            vol_usdt = float(vol_map.get(inst_id, 0.0))
            instruments.append(
                {
                    "coin": coin,
                    "inst_id": inst_id,
                    "ct_val": ct_val,
                    "min_sz": str(row.get("minSz") or "0.01"),
                    "lot_sz": str(row.get("lotSz") or "0.01"),
                    "max_lever": max_lever,
                    "vol_24h_usdt": round(vol_usdt, 2),
                }
            )
            new_ct_map[coin] = ct_val

        pin_rank = {"BTC": 3, "ETH": 2, "SOL": 1}
        instruments.sort(
            key=lambda x: (pin_rank.get(x["coin"], 0), x["vol_24h_usdt"]),
            reverse=True,
        )

        perm_tokens = {tok.strip().lower() for tok in perm.split(",") if tok.strip()}
        is_read_only = bool(perm_tokens) and ("trade" not in perm_tokens)
        can_trade_swap = (acct_lv != "1") and bool(instruments) and (not is_read_only)

        warn_parts: list[str] = []
        if acct_lv == "1":
            warn_parts.append("当前账户为「现货模式」，尚未开通合约交易权限。")
        if pos_mode == "long_short_mode":
            warn_parts.append("当前账户为「双向持仓」，本系统要求「单向持仓（net_mode）」，请在 OKX 合约设置切换后启动。")
        if is_read_only:
            warn_parts.append("当前 API Key 仅为只读权限（缺少 trade 权限），无法实盘下单。")

        total_okx_instruments = len(instruments)
        if allowed_set:
            filtered_insts = [x for x in instruments if x["coin"] in allowed_set]
            # Preserve whitelist coins even if not matched cleanly in public list
            found_coins = {x["coin"] for x in filtered_insts}
            for c_wl in allowed_list:
                if c_wl not in found_coins:
                    filtered_insts.append(
                        {
                            "coin": c_wl,
                            "inst_id": f"{c_wl}-USDT-SWAP",
                            "ct_val": get_swap_ct_val(c_wl),
                            "min_sz": "0.01",
                            "lot_sz": "0.01",
                            "max_lever": 50,
                            "vol_24h_usdt": 0.0,
                        }
                    )
            instruments_out = filtered_insts
        else:
            instruments_out = instruments or list(_DEFAULT_CAP_INSTRUMENTS)

        payload: dict[str, Any] = {
            "configured": True,
            "source": "okx",
            "acct_lv": acct_lv,
            "acct_lv_label": acct_lv_map.get(acct_lv, f"模式 {acct_lv}" if acct_lv else "未知"),
            "pos_mode": pos_mode,
            "pos_mode_label": pos_mode_map.get(pos_mode, pos_mode or "未知"),
            "perm": perm,
            "can_trade_swap": can_trade_swap,
            "allowed_coins": allowed_list,
            "total_okx_instruments": total_okx_instruments,
            "warning": " ".join(warn_parts),
            "instruments": instruments_out,
            "fetched_at": int(now),
        }
        with _OKX_CAP_LOCK:
            _SWAP_CT_VAL_MAP.update(new_ct_map)
            _OKX_CAP_CACHE[uid] = (now, payload)
        return dict(payload)
    except Exception as exc:
        detail = getattr(exc, "detail", None) or str(exc)
        return {
            "configured": True,
            "source": "fallback",
            "acct_lv": "",
            "acct_lv_label": "连接失败",
            "pos_mode": "",
            "pos_mode_label": "未知",
            "perm": "",
            "can_trade_swap": True,
            "allowed_coins": allowed_list,
            "total_okx_instruments": len(default_insts),
            "warning": f"拉取 OKX 合约失败，暂用默认币种列表（{detail}）",
            "instruments": default_insts,
        }


def clamp_pod_leverage(pod: PodConfig, effective_lev: int) -> PodConfig:
    """Return a normalized PodConfig with leverage clamped to effective_lev and max_leverage capped."""
    eff = max(1, int(effective_lev))
    new_params = dict(pod.params or {})
    if "max_leverage" in new_params:
        try:
            new_params["max_leverage"] = round(min(float(new_params["max_leverage"]), float(eff)), 3)
        except (TypeError, ValueError):
            pass
    data = {**pod.__dict__, "leverage": eff, "params": new_params}
    return PodConfig(**data).normalized()


def _update_cached_coin_max_lever(user_id: int, coin: str, cap_lev: int) -> None:
    uid = int(user_id)
    coin_u = coin.strip().upper()
    with _OKX_CAP_LOCK:
        cached = _OKX_CAP_CACHE.get(uid)
        if not cached:
            return
        insts = cached[1].get("instruments")
        if not isinstance(insts, list):
            return
        for item in insts:
            if isinstance(item, dict) and str(item.get("coin", "")).upper() == coin_u:
                prev = int(item.get("max_lever") or cap_lev)
                item["max_lever"] = min(prev, int(cap_lev))


def _is_okx_leverage_limit_error(res: dict[str, Any]) -> bool:
    code = str(res.get("code") or "")
    s_code = ""
    data = res.get("data")
    if isinstance(data, list) and data and isinstance(data[0], dict):
        s_code = str(data[0].get("sCode") or "")
    if code in ("59102", "59105", "51008") or s_code in ("59102", "59105", "51008"):
        return True
    msg = str(res.get("msg") or "").lower()
    if "leverage" in msg and any(k in msg for k in ("exceed", "maximum", "limit", "lower", "max")):
        return True
    return False


class DemoProcessManager:
    """Persistent PID-registry supervisor for detached per-pod run_okx_demo.py processes (per tenant)."""

    def __init__(self, ws: TenantWorkspace, db: UsersDB) -> None:
        self._lock = threading.Lock()
        self.lifecycle_lock = threading.RLock()
        self._ws = ws
        self._users_db = db
        self._registry_path = ws.runtime_procs_path

    def build_child_env(self) -> dict[str, str]:
        env = os.environ.copy()
        for k in (
            "OKX_DEMO_API_KEY",
            "OKX_DEMO_API_SECRET",
            "OKX_DEMO_API_PASSPHRASE",
            "OKX_API_KEY",
            "OKX_API_SECRET",
            "OKX_API_PASSPHRASE",
            "OKX_PROXY_URL",
            "HTTPS_PROXY",
            "HTTP_PROXY",
            "https_proxy",
            "http_proxy",
            "QUANT_LAB_AUTH_USER",
            "QUANT_LAB_AUTH_PASS",
            "QUANT_LAB_AUTH_SECRET",
        ):
            env.pop(k, None)

        raw = self._users_db.get_raw_credentials(self._ws.user_id)
        env["QUANT_LAB_ISOLATED_ENV"] = "1"
        env["QL_AI_INTERLOCK"] = "1" if self._ws.is_legacy_owner else "0"
        env["QUANT_LAB_LOG_DIR"] = str(self._ws.logs_dir)
        if raw["api_key"]:
            env["OKX_DEMO_API_KEY"] = raw["api_key"]
        if raw["api_secret"]:
            env["OKX_DEMO_API_SECRET"] = raw["api_secret"]
        if raw["api_passphrase"]:
            env["OKX_DEMO_API_PASSPHRASE"] = raw["api_passphrase"]
        if raw["proxy_url"]:
            env["OKX_PROXY_URL"] = raw["proxy_url"]
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUNBUFFERED"] = "1"
        return env

    def _pod_log_path(self, pod_id: str) -> Path:
        return self._ws.logs_dir / f"pod_{safe_pod_slug(pod_id)}_console.log"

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
        if entry is None:
            return (
                {"pod_id": pod_id, "running": False, "pid": None, "started_at": None, "exit_code": None},
                False,
            )
        raw_pid = entry.get("pid")
        alive = is_pid_alive(int(raw_pid)) if raw_pid else False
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

    def start_pod(self, pod_id: str) -> dict[str, Any]:
        with self.lifecycle_lock, gate(self._ws.is_legacy_owner):
            return self._start_locked(pod_id)

    def _start_locked(self, pod_id: str) -> dict[str, Any]:
        pods_path = self._ws.pods_path
        cfg = load_pods_config(pods_path, create_if_missing=True)
        matches = [p for p in cfg.pods if p.pod_id == pod_id]
        if not matches:
            raise HTTPException(status_code=404, detail=f"未找到独立仓: {pod_id}")
        if not matches[0].enabled:
            raise HTTPException(
                status_code=400,
                detail=f"独立仓 {pod_id} 未勾选启用，请先勾选启用并保存后再启动。",
            )

        creds = self._users_db.get_masked_credentials(self._ws.user_id)
        if not creds["all_configured"]:
            raise HTTPException(
                status_code=400,
                detail="请先在系统设置中填写并保存您的 OKX 模拟盘 API Key / Secret / Passphrase",
            )

        try:
            rows = PodStateStore(pod_state_file(pod_id, self._ws.state_dir)).read_all()
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if any(r.get("reconciliation") or (r.get("rule_state") or {}).get("pending") for r in rows.values()):
            raise HTTPException(status_code=409, detail="存在未核实的平仓记录，请先对账")
        target_pod = matches[0]
        ensure_free(self._ws.is_legacy_owner, target_pod.coins)
        self._check_coin_conflict(cfg, target_pod)
        for coin in target_pod.coins:
            inst = f"{coin}-USDT-SWAP"
            actual, mode = confirmed_position(self._ws.user_id, inst, target_pod.margin_mode)
            local = float(rows.get(f"{pod_id}::{inst}.OKX", {}).get("virtual_qty", 0))
            if mode != target_pod.margin_mode or not math.isclose(actual, local, abs_tol=1e-9, rel_tol=0):
                raise HTTPException(409, f"{inst} 持仓或保证金模式不符，已拦截启动，请先对账")
        pref = self._preflight_okx_before_pod_start(target_pod)
        if pref.get("effective_leverage"):
            target_pod = clamp_pod_leverage(target_pod, int(pref["effective_leverage"]))
            for idx_p, cfg_p in enumerate(cfg.pods):
                if cfg_p.pod_id == pod_id:
                    cfg.pods[idx_p] = target_pod
                    break
            save_pods_config(cfg, pods_path)

        state_file = pod_state_file(pod_id, self._ws.state_dir)
        log_path = self._pod_log_path(pod_id)
        self._ws.logs_dir.mkdir(parents=True, exist_ok=True)

        with self._lock:
            reg = self._read_registry_unlocked()
            self._check_coin_conflict(cfg, target_pod, reg=reg)
            cur = reg.get(pod_id)
            if cur and is_pid_alive(cur.get("pid")):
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
                "env": {**self.build_child_env(), "QL_POD_STRATEGY_ID": target_pod.strategy_id},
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
                "ai_guard": self._ws.is_legacy_owner,
                "pod_id": pod_id,
                "pid": proc.pid,
                "started_at": ts_now,
                "log_path": str(log_path),
                "exit_code": None,
            }
            self._write_registry_unlocked(reg)
            st, _ = self._entry_to_status(pod_id, reg[pod_id])
            if pref.get("notice"):
                st["leverage_notice"] = pref["notice"]
                st["effective_leverage"] = pref["effective_leverage"]
            return st

    def stop_pod(self, pod_id: str) -> dict[str, Any]:
        with self._lock:
            reg = self._read_registry_unlocked()
            entry = reg.get(pod_id)
            raw_pid = entry.get("pid") if entry else None
            log_path = Path(entry["log_path"]) if entry and entry.get("log_path") else self._pod_log_path(pod_id)

        if raw_pid and is_pid_alive(int(raw_pid)):
            terminate_pid_tree(int(raw_pid))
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

    def _check_coin_conflict(
        self,
        cfg: Any,
        target_pod: PodConfig,
        reg: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        """Enforce 1 active pod per (account, coin) under net_mode."""
        if reg is None:
            with self._lock:
                reg = self._read_registry_unlocked()
        pod_map = {p.pod_id: p for p in cfg.pods}
        target_coins = set(target_pod.coins)
        for other_pid, entry in reg.items():
            if other_pid == target_pod.pod_id:
                continue
            if not is_pid_alive(entry.get("pid")):
                continue
            other_pod = pod_map.get(other_pid)
            if other_pod is None or other_pod.account != target_pod.account:
                continue
            overlap = sorted(target_coins & set(other_pod.coins))
            if overlap:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"启动被拦截：单向持仓模式下，同一账户同一币种同时只允许运行 1 个仓位。"
                        f"当前「{other_pod.name}」({other_pod.pod_id}) 正在运行 {', '.join(overlap)}，请先停止该仓位再启动。"
                    ),
                )

    def _preflight_okx_before_pod_start(self, pod: PodConfig) -> dict[str, Any]:
        """Verify OKX account config is net_mode/futures-enabled and sync leverage+margin mode."""
        caps = fetch_okx_account_capabilities(self._ws.user_id, force_refresh=False)
        if caps.get("acct_lv") == "1":
            raise HTTPException(
                status_code=400,
                detail="当前 OKX 账户为「现货模式」，未开通永续合约交易权限，无法启动。",
            )
        if caps.get("pos_mode") == "long_short_mode":
            raise HTTPException(
                status_code=409,
                detail="当前 OKX 账户为「双向持仓」模式，本系统仅支持「单向持仓（买卖模式）」；请在 OKX 合约设置中切换为单向持仓后再启动。",
            )

        allowed_list = normalize_allowed_coins(
            self._users_db.get_raw_credentials(self._ws.user_id).get("allowed_coins", "")
        )
        if allowed_list:
            allowed_set = set(allowed_list)
            disallowed = [c for c in pod.coins if c not in allowed_set]
            if disallowed:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"币种 {', '.join(disallowed)} 不在您「系统设置」配置的 API Key 允许交易币种白名单"
                        f" ({', '.join(allowed_list)}) 内，请先更新白名单或更换币种。"
                    ),
                )

        mode_cn = "逐仓" if pod.margin_mode == "isolated" else "全仓"
        effective_levs: list[int] = []
        notices: list[str] = []
        for coin in pod.coins:
            inst_id = f"{coin}-USDT-SWAP"
            try:
                res = okx_demo_signed_request(
                    self._ws.user_id,
                    "POST",
                    "/api/v5/account/set-leverage",
                    {
                        "instId": inst_id,
                        "lever": str(int(pod.leverage)),
                        "mgnMode": pod.margin_mode,
                    },
                    timeout=10.0,
                )
            except HTTPException as exc:
                if exc.status_code == 502:
                    lp = self._pod_log_path(pod.pod_id)
                    try:
                        self._ws.logs_dir.mkdir(parents=True, exist_ok=True)
                        ts_w = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                        with lp.open("a", encoding="utf-8") as lf:
                            lf.write(f"{ts_w} [WARN] {pod.pod_id}: 预同步杠杆网络波动跳过 ({inst_id}): {exc.detail}\n")
                    except Exception:
                        pass
                    continue
                raise
            if str(res.get("code")) != "0":
                msg = res.get("msg") or str(res)
                if _is_okx_leverage_limit_error(res) and int(pod.leverage) > 1:
                    cands = [x for x in (75, 50, 40, 30, 25, 20, 15, 10, 5, 3, 2, 1) if x < int(pod.leverage)]
                    matched_cand: int | None = None
                    for cand in cands:
                        probe_res = okx_demo_signed_request(
                            self._ws.user_id,
                            "POST",
                            "/api/v5/account/set-leverage",
                            {
                                "instId": inst_id,
                                "lever": str(cand),
                                "mgnMode": pod.margin_mode,
                            },
                            timeout=10.0,
                        )
                        if str(probe_res.get("code")) == "0":
                            matched_cand = cand
                            break
                    if matched_cand is not None:
                        effective_levs.append(matched_cand)
                        _update_cached_coin_max_lever(self._ws.user_id, coin, matched_cand)
                        notices.append(
                            f"OKX 当前账户对 {inst_id} ({mode_cn}) 最高支持 {matched_cand}x，"
                            f"已自动从 {int(pod.leverage)}x 降档为 {matched_cand}x 并保存"
                        )
                        continue
                raise HTTPException(
                    status_code=400,
                    detail=f"OKX 同步杠杆/保证金模式失败 ({inst_id}, {mode_cn} {pod.leverage}x): {msg}",
                )
        if effective_levs:
            return {
                "effective_leverage": min(effective_levs),
                "adjusted_from": int(pod.leverage),
                "notice": "；".join(notices),
            }
        return {}

    def start_all_enabled(self) -> dict[str, Any]:
        cfg = load_pods_config(self._ws.pods_path, create_if_missing=True)
        enabled = cfg.enabled_pods()
        if not enabled:
            raise HTTPException(status_code=400, detail="请至少启用一个独立仓")

        creds = self._users_db.get_masked_credentials(self._ws.user_id)
        if not creds["all_configured"]:
            raise HTTPException(
                status_code=400,
                detail="请先在系统设置中填写并保存您的 OKX 模拟盘 API Key / Secret / Passphrase",
            )

        started_ids: list[str] = []
        skipped_conflicts: list[str] = []
        for p in enabled:
            if self.pod_status(p.pod_id)["running"]:
                continue
            try:
                self.start_pod(p.pod_id)
                started_ids.append(p.pod_id)
            except HTTPException as exc:
                if exc.status_code == 409 and "启动被拦截" in str(exc.detail):
                    skipped_conflicts.append(f"{p.name}: {exc.detail}")
                    continue
                raise

        already_running = any(self.pod_status(p.pod_id)["running"] for p in enabled)
        if not started_ids and not already_running and skipped_conflicts:
            raise HTTPException(status_code=409, detail="；".join(skipped_conflicts))

        out = self.status()
        out["started_pods"] = started_ids
        out["skipped_conflicts"] = skipped_conflicts
        return out

    def stop_all(self) -> dict[str, Any]:
        with self._lock:
            reg = self._read_registry_unlocked()
            pod_ids = [
                pid_key
                for pid_key, entry in reg.items()
                if entry.get("pid") and is_pid_alive(int(entry["pid"]))
            ]
        for pid_key in pod_ids:
            self.stop_pod(pid_key)
        return self.status()

    def start(self, _payload: Any = None) -> dict[str, Any]:
        return self.start_all_enabled()

    def stop(self) -> dict[str, Any]:
        return self.stop_all()

    def logs(self, pod_id: str | None = None) -> list[str]:
        if pod_id:
            lp = self._pod_log_path(pod_id)
            if lp.exists():
                lines = lp.read_text(encoding="utf-8", errors="replace").splitlines()
                return [ANSI_RE.sub("", line) for line in lines[-250:]]
            return []

        merged: list[str] = []
        if self._ws.logs_dir.exists():
            for lp in sorted(self._ws.logs_dir.glob("pod_*_console.log")):
                lines = lp.read_text(encoding="utf-8", errors="replace").splitlines()
                merged.extend(ANSI_RE.sub("", line) for line in lines[-100:])
        if not merged and self._ws.is_legacy_owner and CONSOLE_LOG_PATH.exists():
            lines = CONSOLE_LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()
            merged.extend(ANSI_RE.sub("", line) for line in lines[-200:])
        return merged[-300:]


def get_proc_mgr(ws: TenantWorkspace) -> DemoProcessManager:
    with PROC_MGRS_LOCK:
        mgr = PROC_MGRS.get(ws.user_id)
        if mgr is None or mgr._ws != ws or mgr._users_db is not users_db:
            mgr = DemoProcessManager(ws, users_db)
            PROC_MGRS[ws.user_id] = mgr
        return mgr


def clean_records(df: pd.DataFrame) -> list[dict[str, Any]]:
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


def read_csv_records(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return clean_records(pd.read_csv(path))


def read_equity_curves(path: Path) -> dict[str, Any]:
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


def ensure_backtest_data_locked(
    coins: list[str],
    exchange: str,
    periods: list[str],
    proxy_url: str | None = None,
    timeframes: list[str] | None = None,
) -> list[str]:
    if not coins:
        return []
    resolved_proxy = (proxy_url or "").strip() or resolve_proxy_url()[0]
    with BACKTEST_DATA_LOCK:
        return ensure_backtest_data(
            coins=coins,
            exchange=exchange,
            periods=periods,
            data_dir=ROOT_DIR / "data",
            proxy_url=resolved_proxy or None,
            timeframes=timeframes,
        )


def pod_open_position_qty(ws: TenantWorkspace, pod_id: str) -> float:
    """Return max absolute virtual open position qty across all instruments for a pod."""
    ledger = read_all_pod_ledgers(ws.state_dir)
    max_qty = 0.0
    for st in ledger.values():
        if str(st.get("pod_id", "")) == pod_id:
            if st.get("reconciliation") or (st.get("rule_state") or {}).get("pending"):
                raise HTTPException(409, f"{pod_id} 有未确认订单，请先对账")
            try:
                max_qty = max(max_qty, abs(float(st.get("virtual_qty", 0.0))))
            except (TypeError, ValueError):
                continue
    return max_qty


def params_equal(a: dict[str, Any], b: dict[str, Any]) -> bool:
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


def trading_fields_changed(old_pod: PodConfig, new_pod: PodConfig) -> bool:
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
            not params_equal(old_pod.params or {}, new_pod.params or {}),
        ]
    )


def pods_snapshot(ws: TenantWorkspace) -> dict[str, Any]:
    cfg = load_pods_config(ws.pods_path, create_if_missing=True)
    ledger = read_all_pod_ledgers(ws.state_dir)
    proc_st = get_proc_mgr(ws).status()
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
        "fill_counts": FillsDB(ws.fills_db_path).count_by_pod(),
        "proc_status": proc_st,
        "backtest_summary": read_csv_records(ws.output_dir / "pods_backtest_summary.csv"),
        "equity_2024": read_equity_curves(ws.output_dir / "pods_equity_2024.csv"),
        "equity_2026": read_equity_curves(ws.output_dir / "pods_equity_2026.csv"),
    }


def validate_user_strategy_id(user_id: int, strategy_id: str) -> None:
    sid = (strategy_id or "").strip()
    if sid in STRATEGY_REGISTRY:
        return
    rec = strategies_db.get_by_id(sid)
    if rec is None or rec.user_id != int(user_id):
        raise HTTPException(status_code=400, detail=f"无效或无权使用的策略: {sid}")


def is_grid_strategy_id(strategy_id: str) -> bool:
    if strategy_id == "perp_trend_grid":
        return True
    rec = strategies_db.get_by_id(strategy_id)
    return bool(rec is not None and rec.engine_type == "custom_grid")


def strategy_usage_sets(ws: TenantWorkspace) -> tuple[set[str], set[str]]:
    """Return (referenced_strategy_ids, locked_strategy_ids) for one user."""
    if not ws.pods_path.exists():
        return set(), set()
    cfg = load_pods_config(ws.pods_path, create_if_missing=False)
    proc_pods = get_proc_mgr(ws).status().get("pods") or {}
    referenced: set[str] = set()
    locked: set[str] = set()
    for p in cfg.pods:
        referenced.add(p.strategy_id)
        is_running = bool((proc_pods.get(p.pod_id) or {}).get("running"))
        if is_running or pod_open_position_qty(ws, p.pod_id) > 1e-9:
            locked.add(p.strategy_id)
    return referenced, locked
