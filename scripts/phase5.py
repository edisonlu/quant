"""Offline preset screening. Run from repository root with python -m scripts.phase5."""
from concurrent.futures import ProcessPoolExecutor
import json
from pathlib import Path

import pandas as pd

from backtest_pods import run_single_pod_backtest
from pods_store import PodConfig
from strategies.registry import spec_from_custom_record
from strategies_store import CustomStrategyRecord, normalize_definition

OUT = Path("output/phase5")
PRESETS = json.loads(Path(__file__).with_name("phase5_presets.json").read_text(encoding="utf8"))
COINS = {"nm_1h_4h_be": "BTC", "fa_1h_4h_be": "SOL", "dip_4h_1d_hwr": "ETH", "grid_15m_wide": "SOL"}
TRAIN = [("2026-02-01", "2026-04-01"), ("2026-04-01", "2026-06-01"), ("2026-06-01", "2026-09-01")]
TEST = ("2026-09-01", "2026-11-30")
HISTORY = ("2024-02-01", "2025-01-01")


def variants(key):
    p = PRESETS[key]
    if p["engineType"] == "custom_grid":
        base = p["grid"]
        changes = {"lev_1.5": dict(max_leverage=1.5), "min_1.3": dict(step_min_pct=.013),
                   "pause_0.25": dict(er_pause_threshold=.25), "stop_1": dict(stop_extra_levels=1)}
    else:
        base = dict(conditions=p["conditions"], sl_mode=p["slMode"], sl_value=p["slValue"],
                    tp_mode=p["tpMode"], tp_tiers=p["tpTiers"], breakeven_after_tp1=p["breakevenAfterTp1"],
                    trail_after_tp1=p["trailAfterTp1"], trail_atr_mult=p["trailMult"],
                    sizing_mode=p["sizingMode"], risk_per_trade=p.get("riskPct", .015),
                    margin_fraction=p.get("marginFrac", .30), max_leverage=p["maxLev"],
                    cooldown_bars=p["cooldown"], exit_on_regime_flip=p["exitRegimeFlip"])
        if key.startswith("dip"):
            changes = {"stop_7": dict(sl_value=7), "margin_30": dict(margin_fraction=.30),
                       "timeout_18": dict(max_hold_bars=18), "regime_exit": dict(exit_on_regime_flip=True)}
        else:
            changes = {"trail_1.5": dict(trail_atr_mult=1.5), "trail_3": dict(trail_atr_mult=3),
                       "runner": dict(tp_tiers=p["tpTiers"][:1]), "risk_1.5": dict(risk_per_trade=.015)}
    return {name: normalize_definition(p["engineType"], {**base, **delta})
            for name, delta in {"base": {}, **changes}.items()}


def evaluate(job, *, definition=None, include_fills=False):
    key, name, stage, window = job
    p = PRESETS[key]
    record = CustomStrategyRecord(key, 1, p["name"], "", p["engineType"], 1,
                                  p["timeframe"], definition if definition is not None else variants(key)[name], "", "")
    pod = PodConfig("research", key, initial_capital_usdt=400, leverage=5, margin_mode="cross",
                    timeframe=p["timeframe"], strategy_id=key, coins=[COINS[key]])
    result = run_single_pod_backtest(pod, window[0][:4], spec_override=spec_from_custom_record(record),
                                     window=window, include_fills=include_fills)
    curve = result.pop("daily_equity")
    result.pop("pod_id")
    result["warmup_bars"] = result["warmup_bars"][COINS[key]]
    return dict(strategy=key, coin=COINS[key], variant=name, stage=stage, **result), curve


def rank(frame):
    # Penalize the worst drawdown. Do not use a holdout result for selection.
    if not frame.stage.isin([f"train{i}" for i in range(1, len(TRAIN) + 1)]).all():
        raise ValueError("Only training windows may be ranked")
    summary = frame.groupby(["strategy", "variant"]).agg(
        median_ret=("ret_pct", "median"), worst_dd=("bar_dd_pct", "min"),
        min_trades=("trades", "min"), total_trades=("trades", "sum"),
        positive=("ret_pct", lambda x: int((x > 0).sum())), windows=("stage", "nunique")).reset_index()
    summary["score"] = summary.median_ret + .5 * summary.worst_dd
    summary["eligible"] = (summary.windows == len(TRAIN)) & (summary.min_trades >= 2) & (summary.total_trades >= 15)
    return summary.sort_values(["strategy", "eligible", "score", "variant"], ascending=[True, False, False, True])


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    training = [(key, v, f"train{i}", w) for key in COINS for v in variants(key)
                for i, w in enumerate(TRAIN, 1)]
    with ProcessPoolExecutor(max_workers=5) as pool:
        rows = [r for r, _ in pool.map(evaluate, training)]
        ranking = rank(pd.DataFrame(rows))
        ranking.to_csv(OUT / "ranking.csv", index=False)
        pd.DataFrame(rows).to_csv(OUT / "training.csv", index=False)
        finalists = {}
        jobs = []
        for key in COINS:
            pool_rows = ranking[(ranking.strategy == key) & (ranking.variant != "base")]
            best = pool_rows.iloc[0]
            # Even a weak winner is compared for diagnostic purposes only.
            finalists[key] = dict(challenger=best.variant, eligible=bool(best.eligible),
                                  definition=variants(key)[best.variant])
            for v in ("base", best.variant):
                jobs.append((key, v, "holdout", TEST))
                if PRESETS[key]["timeframe"] != "15M":
                    jobs.append((key, v, "history", HISTORY))
        (OUT / "finalists.json").write_text(json.dumps(finalists, ensure_ascii=False, indent=2), encoding="utf8")
        print(ranking.to_string(index=False), flush=True)
        curves = {}
        results = []
        for row, curve in pool.map(evaluate, jobs):
            results.append(row)
            curves[(row["stage"], row["strategy"], row["variant"])] = curve
        validation = pd.DataFrame(results)
        validation.to_csv(OUT / "validation.csv", index=False)
        pd.concat(curves, names=["stage", "strategy", "variant", "utc"]).rename("equity").to_csv(OUT / "curves.csv")
        print(validation[["stage", "strategy", "variant", "ret_pct", "bar_dd_pct", "trades", "fees"]].to_string(index=False))


if __name__ == "__main__":
    main()
