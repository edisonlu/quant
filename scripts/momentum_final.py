"""Last offline round. Reuse the frozen simulator, observe sizing without changing orders."""
from pathlib import Path
from functools import partial
import hashlib
import json
import sys
import pandas as pd
from scripts import momentum_trial as trial

OUT = trial.ROOT / "final"
NEW = {"LTC": (.01,.1), "BCH": (.01,.01), "ADA": (.0001,10)}
PLANS = {f"D{i}":trial.Plan(risk=r, weighted=True)
         for i,r in enumerate((.01,.015,.02,.025,.03),1)}
PLANS["B15"] = trial.PLANS["B15"]


def observe(original, counts, plan, bar, equity, qty, unit, previous, step):
    target, base = original(plan, bar, equity, qty, unit, previous, step)
    if not qty and target:
        counts[0] += 1
        counts[1] += int(plan.risk * bar.close > 2 * bar.atr)
    return target, base


def run(tag, data, start, plans):
    rows = []
    for name,plan in plans.items():
        for cost in (1,2):
            balances = []
            counts = [0,0]
            original = trial.target_qty
            try:
                trial.target_qty = partial(observe,original,counts)
                for coin,(px,rates) in data.items():
                    eq,stats = trial.simulate(coin,px,rates,trial.panel(px),start,trial.END,plan,cost)
                    balances.append(eq.rename(coin))
            finally:
                trial.target_qty = original
            curves = pd.concat(balances,axis=1)
            curves.resample("1D").first().to_csv(OUT/f"{tag}_{name}_{cost}.csv")
            rows.append(dict(plan=name,cost=cost,entries=counts[0],capped=counts[1],
                             **trial.metrics(sum(balances))))
    result = pd.DataFrame(rows)
    result.to_csv(OUT/f"{tag}.csv",index=False)
    print(tag,result[['plan','cost','entries','capped','annual','hourly_dd','sharpe']].round(3).to_string(index=False))
    return result


def choose(a,b):
    eligible = pd.concat([a,b]).groupby("plan").hourly_dd.min() >= -20
    return a[a.cost==2].set_index("plan").loc[eligible[eligible].index,"annual"].idxmax()


def main():
    OUT.mkdir(exist_ok=True,parents=True)
    lock = OUT/"selection.json"
    protocol = dict(engine=trial.protocol()['sha256'],
                    script=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
    if sys.argv[1:] == ["select"]:
        a = run("long",{c:trial.load(c) for c in trial.COINS},trial.START,PLANS)
        b = run("old",{c:trial.blind_data(c) for c in trial.BLIND},trial.COMMON,PLANS)
        name = choose(a,b)
        print("Selected",name)
        lock.write_text(json.dumps(dict(**protocol,selected=name),indent=2),encoding="utf8")
    elif sys.argv[1:] == ["validate"]:
        saved = json.loads(lock.read_text(encoding="utf8"))
        name = saved.pop("selected")
        if saved != protocol:
            raise ValueError("Changed protocol")
        trial.SPECS.update(NEW)
        run("new",{c:trial.blind_data(c) for c in NEW},trial.COMMON,{name:PLANS[name]})
    else:
        raise SystemExit("select or validate")


if __name__ == "__main__":
    main()

