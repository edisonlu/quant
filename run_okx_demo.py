"""OKX Demo Trading (simulated perpetuals) runner for the multi-coin PerpATRTrend strategy."""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
from pathlib import Path

from nautilus_trader.adapters.okx import OKX
from nautilus_trader.adapters.okx import OKXDataClientConfig
from nautilus_trader.adapters.okx import OKXExecClientConfig
from nautilus_trader.adapters.okx import OKXLiveDataClientFactory
from nautilus_trader.adapters.okx import OKXLiveExecClientFactory
from nautilus_trader.adapters.okx.providers import OKXInstrumentProvider
from nautilus_trader.config import InstrumentProviderConfig
from nautilus_trader.config import LiveExecEngineConfig
from nautilus_trader.config import LoggingConfig
from nautilus_trader.config import TradingNodeConfig
from nautilus_trader.core import nautilus_pyo3
from nautilus_trader.core.nautilus_pyo3 import OKXContractType
from nautilus_trader.core.nautilus_pyo3 import OKXEnvironment
from nautilus_trader.core.nautilus_pyo3 import OKXInstrumentType
from nautilus_trader.core.nautilus_pyo3 import OKXMarginMode
from nautilus_trader.core.nautilus_pyo3 import OKXRegion
from nautilus_trader.live.node import TradingNode
from nautilus_trader.model.data import BarType
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.model.identifiers import TraderId

from config_store import load_local_env
from config_store import resolve_proxy_url
from pods_store import DEFAULT_STATE_PATH
from pods_store import PodConfig
from pods_store import PodPortfolioConfig
from pods_store import detect_pod_conflicts
from pods_store import load_pods_config
from pods_store import pod_state_file
from strategies.base import BasePodStrategy
from strategies.perp_atr_trend import PerpATRTrend
from strategies.perp_atr_trend import PerpATRTrendConfig
from strategies.registry import build_pod_strategies

_REGION_MAP = {
    "global": OKXRegion.GLOBAL,
    "eea": OKXRegion.EEA,
    "us": OKXRegion.US,
}

_MARGIN_MODE_MAP = {
    "cross": OKXMarginMode.CROSS,
    "isolated": OKXMarginMode.ISOLATED,
}


def resolve_demo_credentials() -> tuple[str | None, str | None, str | None, str | None]:
    """Load local .env (unless isolated tenant env) and return OKX Demo credentials and proxy."""
    if os.getenv("QUANT_LAB_ISOLATED_ENV") == "1":
        api_key = os.getenv("OKX_DEMO_API_KEY") or None
        api_secret = os.getenv("OKX_DEMO_API_SECRET") or None
        api_passphrase = os.getenv("OKX_DEMO_API_PASSPHRASE") or None
        proxy_url = os.getenv("OKX_PROXY_URL", "").strip() or None
        return api_key, api_secret, api_passphrase, proxy_url
    load_local_env(override=False)
    api_key = os.getenv("OKX_DEMO_API_KEY") or os.getenv("OKX_API_KEY")
    api_secret = os.getenv("OKX_DEMO_API_SECRET") or os.getenv("OKX_API_SECRET")
    api_passphrase = os.getenv("OKX_DEMO_API_PASSPHRASE") or os.getenv("OKX_API_PASSPHRASE")
    proxy_url, _ = resolve_proxy_url()
    return api_key, api_secret, api_passphrase, (proxy_url or None)


def build_instrument_ids(coins: list[str]) -> list[str]:
    """Map coin symbols (e.g. BTC) to OKX linear perpetual instrument IDs."""
    return [f"{c.strip().upper()}-USDT-SWAP.OKX" for c in coins if c.strip()]


def build_node_config(
    instrument_ids: list[str],
    api_key: str,
    api_secret: str,
    api_passphrase: str,
    proxy_url: str | None,
    region: OKXRegion,
    margin_mode: OKXMarginMode,
    trader_id_str: str = "OKX-DEMO-001",
    log_file_name: str = "okx_demo",
) -> TradingNodeConfig:
    """Build TradingNodeConfig hard-locked to OKXEnvironment.DEMO."""
    log_dir = os.getenv("QUANT_LAB_LOG_DIR", "").strip() or "logs"
    Path(log_dir).mkdir(parents=True, exist_ok=True)
    provider_cfg = InstrumentProviderConfig(load_ids=frozenset(instrument_ids))

    data_cfg = OKXDataClientConfig(
        api_key=api_key,
        api_secret=api_secret,
        api_passphrase=api_passphrase,
        instrument_types=(OKXInstrumentType.SWAP,),
        contract_types=(OKXContractType.LINEAR,),
        environment=OKXEnvironment.DEMO,  # Hard-locked to DEMO; never LIVE in this script
        region=region,
        proxy_url=proxy_url,
        instrument_provider=provider_cfg,
    )
    exec_cfg = OKXExecClientConfig(
        api_key=api_key,
        api_secret=api_secret,
        api_passphrase=api_passphrase,
        instrument_types=(OKXInstrumentType.SWAP,),
        contract_types=(OKXContractType.LINEAR,),
        environment=OKXEnvironment.DEMO,  # Hard-locked to DEMO; never LIVE in this script
        region=region,
        proxy_url=proxy_url,
        margin_mode=margin_mode,
        use_fills_channel=False,
        use_mm_mass_cancel=False,
        instrument_provider=provider_cfg,
    )
    return TradingNodeConfig(
        trader_id=TraderId(trader_id_str),
        logging=LoggingConfig(
            log_level="INFO",
            log_level_file="INFO",
            log_directory=log_dir,
            log_file_name=log_file_name,
            log_colors=False,
        ),
        exec_engine=LiveExecEngineConfig(reconciliation=True),
        data_clients={OKX: data_cfg},
        exec_clients={OKX: exec_cfg},
    )


def build_strategy_configs(
    instrument_ids: list[str],
    args: argparse.Namespace,
) -> list[PerpATRTrendConfig]:
    """Build PerpATRTrendConfig list for all requested OKX SWAP instruments."""
    configs: list[PerpATRTrendConfig] = []
    for idx, inst_str in enumerate(instrument_ids, start=1):
        inst_id = InstrumentId.from_str(inst_str)
        bar_type = BarType.from_str(f"{inst_str}-4-HOUR-LAST-EXTERNAL")
        configs.append(
            PerpATRTrendConfig(
                instrument_id=inst_id,
                bar_type=bar_type,
                donchian_period=args.donchian,
                er_period=14,
                er_threshold=args.er,
                regime_ema_period=100,
                atr_period=14,
                risk_per_trade=args.risk,
                stop_atr_mult=2.5,
                trail_atr_mult=args.trail,
                max_leverage=args.max_leverage,
                close_positions_on_stop=args.close_on_stop,
                request_historical_bars=True,
                warmup_lookback_hours=500,
                daily_loss_limit_pct=args.daily_loss_limit,
                live_logging=True,
                order_id_tag=f"{idx:03d}",
                use_uuid_client_order_ids=True,
                use_hyphens_in_client_order_ids=False,
            )
        )
    return configs


async def _fetch_demo_instruments(
    instrument_ids: list[str],
    region: OKXRegion,
    proxy_url: str | None,
) -> list:
    """Fetch public OKX DEMO SWAP instrument definitions without needing live keys."""
    base_url = nautilus_pyo3.get_okx_http_base_url(region)
    client = nautilus_pyo3.OKXHttpClient(
        api_key="preflight-public-only",
        api_secret="preflight-public-only",
        api_passphrase="preflight-public-only",
        base_url=base_url,
        environment=OKXEnvironment.DEMO,
        proxy_url=proxy_url,
    )
    provider = OKXInstrumentProvider(
        client=client,
        instrument_types=(OKXInstrumentType.SWAP,),
        contract_types=(OKXContractType.LINEAR,),
        config=InstrumentProviderConfig(load_ids=frozenset(instrument_ids)),
    )
    await provider.initialize()
    return list(provider.list_all())


def _pod_trader_and_log_names(only_pod_id: str) -> tuple[str, str]:
    if not only_pod_id:
        return "OKX-DEMO-001", "okx_demo"
    safe_tag = re.sub(r"[^A-Z0-9]", "", only_pod_id.upper())[:12] or "1"
    safe_slug = re.sub(r"[^a-zA-Z0-9_-]", "_", only_pod_id.strip()) or "pod"
    return f"OKXPOD-{safe_tag}", f"okx_demo_{safe_slug}"


def build_pods_runtime_plan(
    pods_cfg: PodPortfolioConfig,
    state_path: str = str(DEFAULT_STATE_PATH),
    close_on_stop_override: bool | None = None,
    only_pod_id: str = "",
) -> tuple[list[str], list[BasePodStrategy], OKXMarginMode, OKXRegion, list[str], list[PodConfig]]:
    """Build instruments, strategy instances, margin mode, region, warnings, and selected pods."""
    if only_pod_id:
        matches = [p for p in pods_cfg.pods if p.pod_id == only_pod_id]
        if not matches:
            raise ValueError(f"在 pods.json 中未找到独立仓 {only_pod_id!r}。")
        selected_pods = matches
        effective_state_path = (
            str(pod_state_file(only_pod_id))
            if state_path in ("", str(DEFAULT_STATE_PATH))
            else state_path
        )
    else:
        selected_pods = pods_cfg.enabled_pods()
        if not selected_pods:
            raise ValueError("pods.json 中没有已启用的独立仓 (enabled=true)。")
        effective_state_path = state_path or str(DEFAULT_STATE_PATH)

    warnings = detect_pod_conflicts(pods_cfg)
    close_on_stop = (
        pods_cfg.close_on_stop if close_on_stop_override is None else close_on_stop_override
    )

    strategies: list[BasePodStrategy] = []
    instrument_set: list[str] = []
    seen_inst: set[str] = set()
    tag_idx = 1

    for pod in selected_pods:
        built = build_pod_strategies(
            pod=pod,
            exchange="OKX",
            live=True,
            close_on_stop=close_on_stop,
            state_path=effective_state_path,
            tag_index_start=tag_idx,
        )
        tag_idx += len(built)
        for inst_str, strat in built:
            strategies.append(strat)
            if inst_str not in seen_inst:
                seen_inst.add(inst_str)
                instrument_set.append(inst_str)

    modes = {p.margin_mode for p in selected_pods}
    margin_mode = OKXMarginMode.ISOLATED if "isolated" in modes else OKXMarginMode.CROSS
    region = _REGION_MAP.get(pods_cfg.region, OKXRegion.GLOBAL)
    return instrument_set, strategies, margin_mode, region, warnings, selected_pods


def run_preflight_check(
    instrument_ids: list[str],
    args: argparse.Namespace,
    region: OKXRegion,
    margin_mode: OKXMarginMode,
    pods_cfg: PodPortfolioConfig | None = None,
    only_pod_id: str = "",
) -> int:
    """Validate environment variables, live OKX DEMO public specs, and node configuration."""
    api_key, api_secret, api_passphrase, proxy_url = resolve_demo_credentials()

    print("=== OKX Demo Trading Pre-flight Check ===")
    env_items = [
        ("OKX_DEMO_API_KEY (or OKX_API_KEY)", bool(api_key)),
        ("OKX_DEMO_API_SECRET (or OKX_API_SECRET)", bool(api_secret)),
        ("OKX_DEMO_API_PASSPHRASE (or OKX_API_PASSPHRASE)", bool(api_passphrase)),
    ]
    all_keys_ok = True
    for label, present in env_items:
        status = "[OK]" if present else "[MISSING]"
        print(f"  {status} {label}")
        all_keys_ok = all_keys_ok and present
    print(f"  [INFO] OKX_PROXY_URL = {proxy_url or '(none)'}")

    selected_pods: list[PodConfig] = []
    if pods_cfg is not None:
        _, _, _, _, pod_warnings, selected_pods = build_pods_runtime_plan(
            pods_cfg,
            only_pod_id=only_pod_id,
        )
        title = (
            f"Single-Pod Plan ({only_pod_id})"
            if only_pod_id
            else f"Multi-Pod Isolated Plan ({len(selected_pods)} enabled pod(s))"
        )
        print(f"\n=== {title} ===")
        for p in selected_pods:
            print(
                f"  [POD] {p.pod_id} ({p.name}) | capital={p.initial_capital_usdt:.2f} USDT | "
                f"mode={p.margin_mode} {p.leverage}x | {p.strategy_id} @ {p.timeframe} | coins={','.join(p.coins)}"
            )
        for w in pod_warnings:
            print(f"  [WARN] {w}")

    print("\nConnecting to OKX DEMO public instruments endpoint...")
    instruments = asyncio.run(_fetch_demo_instruments(instrument_ids, region, proxy_url))
    found_ids = {str(inst.id) for inst in instruments}
    for inst in sorted(instruments, key=lambda x: str(x.id)):
        print(
            f"  [OK] {inst.id} | multiplier={inst.multiplier} | "
            f"size_inc={inst.size_increment} | min_qty={inst.min_quantity} | "
            f"price_inc={inst.price_increment}"
        )
    missing = [iid for iid in instrument_ids if iid not in found_ids]
    if missing:
        print(f"  [ERROR] Missing instruments from OKX DEMO: {missing}")
        return 1

    trader_id_str, log_file_name = _pod_trader_and_log_names(only_pod_id)
    # Validate full TradingNodeConfig and Strategy configs without starting live streams.
    build_node_config(
        instrument_ids=instrument_ids,
        api_key=api_key or "preflight-placeholder",
        api_secret=api_secret or "preflight-placeholder",
        api_passphrase=api_passphrase or "preflight-placeholder",
        proxy_url=proxy_url,
        region=region,
        margin_mode=margin_mode,
        trader_id_str=trader_id_str,
        log_file_name=log_file_name,
    )
    if pods_cfg is not None:
        _, pod_strats, _, _, _, _ = build_pods_runtime_plan(pods_cfg, only_pod_id=only_pod_id)
        strat_count = len(pod_strats)
        mode_str = "isolated" if margin_mode == OKXMarginMode.ISOLATED else "cross"
        region_str = pods_cfg.region
    else:
        strat_count = len(build_strategy_configs(instrument_ids, args))
        mode_str = args.margin_mode
        region_str = args.region
    print(
        f"\n[OK] TradingNodeConfig ({trader_id_str}) & {strat_count} Strategy instance(s) validated "
        f"(environment=DEMO, region={region_str}, margin_mode={mode_str})."
    )

    if not all_keys_ok:
        print(
            "\n提示：公共行情与配置校验已全部通过，但尚未检测到 OKX Demo API 环境变量。"
            "启动实盘/模拟盘前，请先按 docs/OKX_DEMO_GUIDE.md 设置那 3 个环境变量。"
        )
    else:
        print("\n[READY] 所有密钥与 OKX Demo 连通性检查已通过，可直接去掉 --check 启动模拟盘。")
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run PerpATRTrend or Multi-Pod portfolio on OKX Demo Trading")
    parser.add_argument("--check", action="store_true", help="Run read-only preflight check and exit")
    parser.add_argument(
        "--pods-config",
        default="",
        help="Optional path to pods.json for multi-pod isolated-capital execution",
    )
    parser.add_argument(
        "--pod-id",
        default="",
        help="Optional pod_id inside pods.json to run as an independent single-pod process",
    )
    parser.add_argument(
        "--pods-state",
        default="",
        help="Path to persistent pod ledger JSON (defaults to state/pod_<id>.json in --pod-id mode)",
    )
    parser.add_argument("--coins", default="BTC,ETH,SOL", help="Comma-separated coins (default: BTC,ETH,SOL)")
    parser.add_argument("--risk", type=float, default=0.006, help="Risk per trade fraction (default: 0.006)")
    parser.add_argument("--max-leverage", type=float, default=0.80, help="Max leverage per coin (default: 0.80)")
    parser.add_argument("--donchian", type=int, default=25, help="Donchian channel period (default: 25)")
    parser.add_argument("--er", type=float, default=0.28, help="EfficiencyRatio threshold (default: 0.28)")
    parser.add_argument("--trail", type=float, default=3.0, help="Trailing ATR stop multiplier (default: 3.0)")
    parser.add_argument(
        "--daily-loss-limit",
        type=float,
        default=0.03,
        help="Daily loss circuit breaker fraction (default: 0.03 = 3%%)",
    )
    parser.add_argument("--margin-mode", choices=["cross", "isolated"], default="cross")
    parser.add_argument("--region", choices=["global", "eea", "us"], default="global")
    parser.add_argument(
        "--close-on-stop",
        action="store_true",
        help="Close all open positions on process stop (default: False to preserve positions on restart)",
    )
    return parser.parse_args()


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    args = parse_args()

    pods_cfg: PodPortfolioConfig | None = None
    pod_strategies: list[BasePodStrategy] = []
    pod_warnings: list[str] = []
    selected_pods: list[PodConfig] = []
    only_pod_id = args.pod_id.strip()

    if args.pods_config:
        pods_cfg = load_pods_config(Path(args.pods_config), create_if_missing=True)
        (
            instrument_ids,
            pod_strategies,
            margin_mode,
            region,
            pod_warnings,
            selected_pods,
        ) = build_pods_runtime_plan(
            pods_cfg=pods_cfg,
            state_path=args.pods_state,
            close_on_stop_override=True if args.close_on_stop else None,
            only_pod_id=only_pod_id,
        )
    else:
        coins = [c.strip().upper() for c in args.coins.split(",") if c.strip()]
        if not coins:
            print("[ERROR] --coins cannot be empty")
            return 1
        instrument_ids = build_instrument_ids(coins)
        region = _REGION_MAP[args.region]
        margin_mode = _MARGIN_MODE_MAP[args.margin_mode]

    if args.check:
        return run_preflight_check(
            instrument_ids,
            args,
            region,
            margin_mode,
            pods_cfg=pods_cfg,
            only_pod_id=only_pod_id,
        )

    api_key, api_secret, api_passphrase, proxy_url = resolve_demo_credentials()
    if not (api_key and api_secret and api_passphrase):
        print(
            "[ERROR] 未检测到 OKX 模拟盘 API 密钥。\n"
            "推荐方式 1：运行可视化控制台 `.venv\\Scripts\\python app.py`，打开 http://127.0.0.1:8001 直接在页面里填写并保存密钥。\n"
            "方式 2：复制 `.env.example` 为 `.env`，填入 OKX_DEMO_API_KEY / SECRET / PASSPHRASE。\n"
            "详细步骤请查看 docs/OKX_DEMO_GUIDE.md。"
        )
        return 1

    trader_id_str, log_file_name = _pod_trader_and_log_names(only_pod_id)
    node_cfg = build_node_config(
        instrument_ids=instrument_ids,
        api_key=api_key,
        api_secret=api_secret,
        api_passphrase=api_passphrase,
        proxy_url=proxy_url,
        region=region,
        margin_mode=margin_mode,
        trader_id_str=trader_id_str,
        log_file_name=log_file_name,
    )
    node = TradingNode(config=node_cfg)
    node.add_data_client_factory(OKX, OKXLiveDataClientFactory)
    node.add_exec_client_factory(OKX, OKXLiveExecClientFactory)

    if pods_cfg is not None:
        for w in pod_warnings:
            print(f"[WARN] {w}")
        for strat in pod_strategies:
            node.trader.add_strategy(strat)
    else:
        for strat_cfg in build_strategy_configs(instrument_ids, args):
            node.trader.add_strategy(PerpATRTrend(config=strat_cfg))

    node.build()
    if pods_cfg is not None:
        total_cap = sum(p.initial_capital_usdt for p in selected_pods)
        ledger_shown = (
            args.pods_state
            or (str(pod_state_file(only_pod_id)) if only_pod_id else str(DEFAULT_STATE_PATH))
        )
        print(
            f"[OKX DEMO] 启动独立仓节点：{len(selected_pods)} 个仓位 (合计 {total_cap:.0f} USDT) | "
            f"Trader={trader_id_str} | 标的: {', '.join(instrument_ids)} | 账本: {ledger_shown} | 按 Ctrl+C 安全停止"
        )
    else:
        print(
            f"[OKX DEMO] 启动节点：{', '.join(instrument_ids)} | 4h ATR 趋势策略 | "
            f"risk={args.risk:.3%}/币 | daily_loss_limit={args.daily_loss_limit:.1%} | 按 Ctrl+C 安全停止"
        )
    try:
        node.run()
    except KeyboardInterrupt:
        print("\n[OKX DEMO] 收到中断信号，正在安全停止节点...")
    finally:
        node.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
