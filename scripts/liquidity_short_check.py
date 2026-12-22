"""One diagnostic ablation. No adjustments to price, exit or risk parameters."""
import pandas as pd
from scripts.lowfreq import COINS, START, load
from scripts.liquidity_trial import replay, signals, metrics
from scripts.liquidity_review import OUT


def main():
    OUT.mkdir(parents=True,exist_ok=True)
    data = {}
    for coin in COINS:
        px,rates = load(coin)
        frame = px.join(signals(px)).assign(rate=rates.funding_rate.reindex(px.index,fill_value=0))
        frame["side"] = frame.side.clip(upper=0)
        data[coin] = frame.loc[START:pd.Timestamp("2026-11-09",tz="UTC")]
    rows = []
    for plan in ("L1","L2","L3"):
        for cost in (1,2):
            runs = [replay(c,f,plan,cost) for c,f in data.items()]
            eq = sum(curve for curve,_ in runs)
            orders = pd.concat([log for _,log in runs])
            assert orders.side.eq(-1).all()
            rows.append(dict(plan=plan,cost=cost,signals=len(orders),filled=orders.marked.sum(),
                             **metrics(eq)))
    result = pd.DataFrame(rows)
    result.to_csv(OUT/"short_only.csv",index=False)
    print(result.round(3).to_string(index=False))


if __name__=="__main__":
    main()
