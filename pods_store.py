"""Pod (independent isolated-capital sleeve) configuration and persistent ledger store."""

from __future__ import annotations

import json
import math
import shutil
import os
import threading
from dataclasses import asdict
from dataclasses import dataclass
from dataclasses import field
from datetime import datetime
from datetime import timezone
from pathlib import Path
from typing import Any

DEFAULT_PODS_PATH = Path("pods.json")
DEFAULT_STATE_DIR = Path("state")
DEFAULT_STATE_PATH = DEFAULT_STATE_DIR / "pods_state.json"


def pod_state_file(pod_id: str, state_dir: Path = DEFAULT_STATE_DIR) -> Path:
    """Return an isolated per-pod ledger file path (avoids cross-process write races)."""
    safe_id = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in pod_id.strip())
    return state_dir / f"pod_{safe_id}.json"


def read_all_pod_ledgers(state_dir: Path = DEFAULT_STATE_DIR) -> dict[str, dict[str, Any]]:
    """Merge legacy pods_state.json and all per-pod state/pod_*.json ledgers."""
    merged: dict[str, dict[str, Any]] = {}
    legacy = state_dir / "pods_state.json"
    if legacy.exists():
        merged.update(PodStateStore(legacy).read_all())
    if state_dir.exists():
        for backup in state_dir.glob("pod_*.json.bak"):
            if not backup.with_suffix("").exists():
                raise LedgerReadError(f"账本 {backup.with_suffix('').name} 丢失，请核对备份及持仓")
        for p in sorted(state_dir.glob("pod_*.json")):
            merged.update(PodStateStore(p).read_all())
    return merged

_STATE_LOCK = threading.Lock()
VALID_TIMEFRAMES = ("5M", "15M", "1H", "4H", "1D")
_TF_ALIASES = {"5MIN": "5M", "15MIN": "15M"}


@dataclass
class PodConfig:
    """Configuration for one independent trading pod (独立仓)."""

    pod_id: str
    name: str
    enabled: bool = True
    account: str = "default"
    initial_capital_usdt: float = 100.0
    margin_mode: str = "isolated"
    leverage: int = 3
    strategy_id: str = "perp_atr_trend"
    timeframe: str = "4H"
    coins: list[str] = field(default_factory=lambda: ["BTC"])
    daily_loss_limit_pct: float = 0.0
    params: dict[str, Any] = field(default_factory=dict)

    def normalized(self) -> PodConfig:
        """Return a validated, normalized copy of this pod config."""
        pid = self.pod_id.strip()
        if not pid:
            raise ValueError("pod_id cannot be empty")
        mode = self.margin_mode.strip().lower()
        if mode not in ("isolated", "cross"):
            raise ValueError(f"Pod {pid}: margin_mode must be 'isolated' or 'cross', got {mode!r}")
        tf = _TF_ALIASES.get(self.timeframe.strip().upper(), self.timeframe.strip().upper())
        if tf not in VALID_TIMEFRAMES:
            raise ValueError(
                f"Pod {pid}: timeframe must be one of {VALID_TIMEFRAMES}, got {tf!r}"
            )
        if self.initial_capital_usdt <= 0:
            raise ValueError(f"Pod {pid}: initial_capital_usdt must be > 0")
        if self.leverage < 1 or self.leverage > 100:
            raise ValueError(f"Pod {pid}: leverage must be between 1 and 100")
        coins = list(dict.fromkeys(c.strip().upper() for c in self.coins if c.strip()))
        if not coins:
            raise ValueError(f"Pod {pid}: coins cannot be empty")
        dll = float(self.daily_loss_limit_pct)
        if dll < 0.0 or dll > 0.5:
            raise ValueError(f"Pod {pid}: daily_loss_limit_pct must be between 0.0 and 0.5, got {dll}")

        params = dict(self.params or {})
        if "max_leverage" in params:
            max_lev = float(params["max_leverage"])
            if max_lev <= 0 or max_lev > float(self.leverage):
                raise ValueError(
                    f"Pod {pid}: 名义杠杆上限 ({max_lev}x) 不能大于保证金杠杆 ({self.leverage}x)"
                )
        if "risk_per_trade" in params:
            risk = float(params["risk_per_trade"])
            if risk <= 0 or risk > 0.2:
                raise ValueError(f"Pod {pid}: risk_per_trade must be in (0, 0.2], got {risk}")
        if "er_threshold" in params:
            er = float(params["er_threshold"])
            if er < 0.0 or er > 1.0:
                raise ValueError(f"Pod {pid}: er_threshold must be in [0, 1], got {er}")
        if "donchian_period" in params:
            dc = int(params["donchian_period"])
            if dc < 2:
                raise ValueError(f"Pod {pid}: donchian_period must be >= 2, got {dc}")
        if "trail_atr_mult" in params:
            trail = float(params["trail_atr_mult"])
            if trail <= 0:
                raise ValueError(f"Pod {pid}: trail_atr_mult must be > 0, got {trail}")
        if "tp_roi_pct" in params:
            tp_roi = float(params["tp_roi_pct"])
            if tp_roi <= 0 or tp_roi > 5.0:
                raise ValueError(f"Pod {pid}: tp_roi_pct must be in (0, 5.0], got {tp_roi}")
        if "sl_roi_pct" in params:
            sl_roi = float(params["sl_roi_pct"])
            if sl_roi <= 0 or sl_roi > 0.95:
                raise ValueError(f"Pod {pid}: sl_roi_pct must be in (0, 0.95], got {sl_roi}")
        if "margin_fraction" in params:
            mfrac = float(params["margin_fraction"])
            if mfrac <= 0 or mfrac > 1.0:
                raise ValueError(f"Pod {pid}: margin_fraction must be in (0, 1.0], got {mfrac}")
        if "ema_period" in params:
            ema_p = int(params["ema_period"])
            if ema_p < 0:
                raise ValueError(f"Pod {pid}: ema_period must be >= 0, got {ema_p}")
        if "min_streak" in params:
            st_n = int(params["min_streak"])
            if st_n < 1:
                raise ValueError(f"Pod {pid}: min_streak must be >= 1, got {st_n}")
        if "min_body_atr" in params:
            ba = float(params["min_body_atr"])
            if ba < 0:
                raise ValueError(f"Pod {pid}: min_body_atr must be >= 0, got {ba}")
        if "min_vol_ratio" in params:
            vr = float(params["min_vol_ratio"])
            if vr < 0:
                raise ValueError(f"Pod {pid}: min_vol_ratio must be >= 0, got {vr}")
        if "levels" in params:
            lv = int(params["levels"])
            if lv < 2 or lv > 20:
                raise ValueError(f"Pod {pid}: levels must be between 2 and 20, got {lv}")
        if "atr_mult" in params:
            am = float(params["atr_mult"])
            if am <= 0:
                raise ValueError(f"Pod {pid}: atr_mult must be > 0, got {am}")
        if "step_min_pct" in params:
            smin = float(params["step_min_pct"])
            if smin < 0.002 or smin > 0.2:
                raise ValueError(f"Pod {pid}: step_min_pct must be in [0.002, 0.2], got {smin}")
        if "step_max_pct" in params:
            smax = float(params["step_max_pct"])
            smin_cmp = float(params.get("step_min_pct", 0.002))
            if smax < smin_cmp or smax > 0.5:
                raise ValueError(f"Pod {pid}: step_max_pct must be in [{smin_cmp}, 0.5], got {smax}")
        if "er_pause_threshold" in params:
            ep = float(params["er_pause_threshold"])
            if ep <= 0 or ep > 1.0:
                raise ValueError(f"Pod {pid}: er_pause_threshold must be in (0, 1.0], got {ep}")
        if "cooldown_bars" in params:
            cb = int(params["cooldown_bars"])
            if cb < 0:
                raise ValueError(f"Pod {pid}: cooldown_bars must be >= 0, got {cb}")

        return PodConfig(
            pod_id=pid,
            name=self.name.strip() or pid,
            enabled=bool(self.enabled),
            account=self.account.strip() or "default",
            initial_capital_usdt=float(self.initial_capital_usdt),
            margin_mode=mode,
            leverage=int(self.leverage),
            strategy_id=self.strategy_id.strip(),
            timeframe=tf,
            coins=coins,
            daily_loss_limit_pct=dll,
            params=params,
        )


@dataclass
class PodPortfolioConfig:
    """Top-level multi-pod configuration."""

    version: int = 1
    region: str = "global"
    close_on_stop: bool = False
    total_budget_usdt: float = 1000.0
    pods: list[PodConfig] = field(default_factory=list)

    def enabled_pods(self) -> list[PodConfig]:
        return [p for p in self.pods if p.enabled]


def default_pods_portfolio() -> PodPortfolioConfig:
    """Create the default 3 x 100 USDT isolated-margin pod template (BTC / ETH / SOL)."""
    base_params = {
        "donchian_period": 25,
        "er_period": 14,
        "er_threshold": 0.28,
        "regime_ema_period": 100,
        "atr_period": 14,
        "risk_per_trade": 0.012,
        "stop_atr_mult": 2.5,
        "trail_atr_mult": 3.0,
        "max_leverage": 1.5,
    }
    return PodPortfolioConfig(
        version=1,
        region="global",
        close_on_stop=False,
        total_budget_usdt=1000.0,
        pods=[
            PodConfig(
                pod_id="pod_1_btc",
                name="BTC · 4H 趋势突破",
                enabled=True,
                account="default",
                initial_capital_usdt=100.0,
                margin_mode="isolated",
                leverage=3,
                strategy_id="perp_atr_trend",
                timeframe="4H",
                coins=["BTC"],
                daily_loss_limit_pct=0.0,
                params=dict(base_params),
            ),
            PodConfig(
                pod_id="pod_2_eth",
                name="ETH · 4H 趋势突破",
                enabled=True,
                account="default",
                initial_capital_usdt=100.0,
                margin_mode="isolated",
                leverage=3,
                strategy_id="perp_atr_trend",
                timeframe="4H",
                coins=["ETH"],
                daily_loss_limit_pct=0.0,
                params=dict(base_params),
            ),
            PodConfig(
                pod_id="pod_3_sol",
                name="SOL · 4H 趋势突破",
                enabled=True,
                account="default",
                initial_capital_usdt=100.0,
                margin_mode="isolated",
                leverage=3,
                strategy_id="perp_atr_trend",
                timeframe="4H",
                coins=["SOL"],
                daily_loss_limit_pct=0.0,
                params=dict(base_params),
            ),
        ],
    )


def save_pods_config(
    cfg: PodPortfolioConfig,
    path: Path = DEFAULT_PODS_PATH,
) -> Path:
    """Validate and atomically save PodPortfolioConfig to JSON."""
    total_budget = float(cfg.total_budget_usdt)
    if total_budget <= 0:
        raise ValueError("总仓位上限 (total_budget_usdt) 必须大于 0。")

    norm_pods = [p.normalized() for p in cfg.pods]
    seen_ids: set[str] = set()
    for p in norm_pods:
        if p.pod_id in seen_ids:
            raise ValueError(f"Duplicate pod_id: {p.pod_id}")
        seen_ids.add(p.pod_id)

    enabled_sum = sum(p.initial_capital_usdt for p in norm_pods if p.enabled)
    if enabled_sum > total_budget + 1e-6:
        raise ValueError(
            f"已启用独立仓累计本金 ({enabled_sum:.2f} USDT) 超过总仓位上限 ({total_budget:.2f} USDT)，"
            "请调低仓位金额、停用部分仓位，或提高总仓位上限。"
        )

    payload = {
        "version": int(cfg.version),
        "region": cfg.region.strip().lower() or "global",
        "close_on_stop": bool(cfg.close_on_stop),
        "total_budget_usdt": round(total_budget, 2),
        "pods": [asdict(p) for p in norm_pods],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


def load_pods_config(
    path: Path = DEFAULT_PODS_PATH,
    create_if_missing: bool = True,
) -> PodPortfolioConfig:
    """Load PodPortfolioConfig from JSON, optionally initializing the 3x100U default."""
    if not path.exists():
        default_cfg = default_pods_portfolio()
        if create_if_missing:
            save_pods_config(default_cfg, path)
        return default_cfg

    raw = json.loads(path.read_text(encoding="utf-8"))
    pods = [PodConfig(**item).normalized() for item in raw.get("pods", [])]
    enabled_sum = sum(p.initial_capital_usdt for p in pods if p.enabled)
    raw_budget = raw.get("total_budget_usdt")
    total_budget = float(raw_budget) if raw_budget is not None else max(1000.0, enabled_sum)
    return PodPortfolioConfig(
        version=int(raw.get("version", 1)),
        region=str(raw.get("region", "global")).strip().lower(),
        close_on_stop=bool(raw.get("close_on_stop", False)),
        total_budget_usdt=total_budget,
        pods=pods,
    )


def detect_pod_conflicts(
    cfg: PodPortfolioConfig,
    running_pod_ids: set[str] | None = None,
) -> list[str]:
    """Return warnings for shared instruments or mixed margin modes among active/target pods."""
    warnings: list[str] = []
    if running_pod_ids is not None:
        target_pods = [p for p in cfg.pods if p.pod_id in running_pod_ids]
        if len(target_pods) < 2:
            return warnings
    else:
        target_pods = cfg.enabled_pods()
        if not target_pods:
            warnings.append("当前没有任何已启用的独立仓（enabled=true）。")
            return warnings

    # Check shared (account, coin) pairs & cross margin usage
    coin_owners: dict[tuple[str, str], list[str]] = {}
    cross_pods: list[str] = []
    for pod in target_pods:
        if pod.margin_mode == "cross":
            cross_pods.append(pod.name)
        for coin in pod.coins:
            coin_owners.setdefault((pod.account, coin), []).append(pod.pod_id)

    for (acct, coin), owners in sorted(coin_owners.items()):
        if len(owners) > 1:
            warnings.append(
                f"币种 {coin} 当前同时处于激活/运行状态的方案有 {len(owners)} 个 ({', '.join(owners)})："
                f"单向持仓下建议每币种仅保留 1 个激活方案，请在 {coin} 卡片内点「设为当前」或「切换并启动」自动切换为单活。"
            )

    if cross_pods:
        warnings.append(
            f"以下币种使用「全仓模式」({', '.join(cross_pods)})："
            "全仓将共享 OKX 账户全部可用保证金，极端插针不再按本金物理隔离强平风险。"
        )

    return warnings


@dataclass
class PodLedgerState:
    """Runtime ledger state for one (pod_id, instrument_id) slice."""

    pod_id: str
    instrument_id: str
    initial_capital_usdt: float
    realized_pnl_usdt: float = 0.0
    total_fees_usdt: float = 0.0
    virtual_qty: float = 0.0  # signed contracts: >0 long, <0 short, 0 flat
    entry_price: float | None = None
    extreme_price: float | None = None
    trades_count: int = 0
    wins_count: int = 0
    last_bar_ts_ns: int = 0
    updated_at: str = ""
    rule_state: dict[str, Any] = field(default_factory=dict)
    reconciliation: str = ""

    def equity_usdt(self, mark_price: float | None = None, multiplier: float = 1.0) -> float:
        """Independent pod equity = initial + realized - fees + unrealized MTM."""
        eq = self.initial_capital_usdt + self.realized_pnl_usdt - self.total_fees_usdt
        if (
            abs(self.virtual_qty) > 1e-12
            and self.entry_price is not None
            and mark_price is not None
        ):
            eq += self.virtual_qty * multiplier * (mark_price - self.entry_price)
        return eq


class LedgerReadError(ValueError):
    """Existing ledger is unreadable. Never replace it with fresh state."""


class PodStateStore:
    """Thread-safe JSON persistence for per-pod isolated ledgers."""

    def __init__(self, path: Path = DEFAULT_STATE_PATH) -> None:
        self.path = path

    @staticmethod
    def _key(pod_id: str, instrument_id: str) -> str:
        return f"{pod_id}::{instrument_id}"

    def _read_all_unlocked(self) -> dict[str, dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not data:
                raise ValueError("缺少账本记录")
            for key, row in data.items():
                if not isinstance(row, dict) or key != self._key(row["pod_id"], row["instrument_id"]):
                    raise ValueError("账本标识不匹配")
                if not isinstance(row.get("rule_state", {}), dict):
                    raise ValueError("无效止盈状态")
                qty = float(row["virtual_qty"])
                entry = float(row.get("entry_price") or 0)
                if not math.isfinite(qty) or not math.isfinite(entry) or (qty and entry <= 0):
                    raise ValueError("无效持仓或开仓均价")
                for name in ("initial_capital_usdt", "realized_pnl_usdt", "total_fees_usdt"):
                    if not math.isfinite(float(row.get(name, 0))):
                        raise ValueError("无效账本金额")
            return data
        except FileNotFoundError:
            if not self.path.with_suffix(".json.bak").exists():
                return {}
            raise LedgerReadError(f"账本 {self.path.name} 丢失，请核对备份及持仓")
        except (OSError, ValueError, KeyError, TypeError, OverflowError) as exc:
            raise LedgerReadError(f"账本 {self.path.name} 读取失败，请核对备份及持仓") from exc

    def _write_all_unlocked(self, data: dict[str, dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        if self.path.exists():
            backup = self.path.with_suffix(".json.bak")
            staging = backup.with_suffix(".bak.tmp")
            shutil.copyfile(self.path, staging)
            os.replace(staging, backup)
        os.replace(tmp, self.path)

    def load_or_init(
        self,
        pod_id: str,
        instrument_id: str,
        initial_capital_usdt: float,
    ) -> PodLedgerState:
        """Load saved ledger state for (pod_id, instrument_id) or initialize a fresh one."""
        k = self._key(pod_id, instrument_id)
        with _STATE_LOCK:
            all_data = self._read_all_unlocked()
            raw = all_data.get(k)
            if raw is None:
                st = PodLedgerState(
                    pod_id=pod_id,
                    instrument_id=instrument_id,
                    initial_capital_usdt=float(initial_capital_usdt),
                    updated_at=datetime.now(timezone.utc).isoformat(),
                )
                all_data[k] = asdict(st)
                self._write_all_unlocked(all_data)
                return st
            cfg_cap = float(initial_capital_usdt)
            stored_cap = float(raw.get("initial_capital_usdt", cfg_cap))
            effective_cap = cfg_cap if cfg_cap > 0 else stored_cap
            st = PodLedgerState(
                pod_id=str(raw.get("pod_id", pod_id)),
                instrument_id=str(raw.get("instrument_id", instrument_id)),
                initial_capital_usdt=effective_cap,
                realized_pnl_usdt=float(raw.get("realized_pnl_usdt", 0.0)),
                total_fees_usdt=float(raw.get("total_fees_usdt", 0.0)),
                virtual_qty=float(raw.get("virtual_qty", 0.0)),
                entry_price=(
                    float(raw["entry_price"]) if raw.get("entry_price") is not None else None
                ),
                extreme_price=(
                    float(raw["extreme_price"]) if raw.get("extreme_price") is not None else None
                ),
                trades_count=int(raw.get("trades_count", 0)),
                wins_count=int(raw.get("wins_count", 0)),
                last_bar_ts_ns=int(raw.get("last_bar_ts_ns", 0)),
                updated_at=str(raw.get("updated_at", "")),
                rule_state=dict(raw.get("rule_state") or {}),
                reconciliation=str(raw.get("reconciliation") or ""),
            )
            if cfg_cap > 0 and abs(stored_cap - cfg_cap) > 1e-6:
                st.updated_at = datetime.now(timezone.utc).isoformat()
                all_data[k] = asdict(st)
                self._write_all_unlocked(all_data)
            return st

    def sync_initial_capital(
        self,
        pod_id: str,
        instrument_id: str,
        initial_capital_usdt: float,
    ) -> bool:
        """Sync configured initial_capital_usdt into an existing persisted pod ledger."""
        if initial_capital_usdt <= 0 or not self.path.exists():
            return False
        k = self._key(pod_id, instrument_id)
        with _STATE_LOCK:
            all_data = self._read_all_unlocked()
            raw = all_data.get(k)
            if isinstance(raw, dict) and abs(float(raw.get("initial_capital_usdt", 0.0)) - float(initial_capital_usdt)) > 1e-6:
                raw["initial_capital_usdt"] = float(initial_capital_usdt)
                raw["updated_at"] = datetime.now(timezone.utc).isoformat()
                self._write_all_unlocked(all_data)
                return True
            return False

    def save(self, state: PodLedgerState) -> None:
        """Persist updated ledger state atomically."""
        k = self._key(state.pod_id, state.instrument_id)
        state.updated_at = datetime.now(timezone.utc).isoformat()
        with _STATE_LOCK:
            all_data = self._read_all_unlocked()
            all_data[k] = asdict(state)
            self._write_all_unlocked(all_data)

    def read_all(self) -> dict[str, dict[str, Any]]:
        """Read snapshot of all persisted pod ledgers."""
        with _STATE_LOCK:
            return self._read_all_unlocked()
