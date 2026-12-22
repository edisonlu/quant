"""Closed position accounting. Positive fee = cost, positive funding = receipt."""
import math

import numpy as np
import pandas as pd

H = pd.Timedelta(hours=1)
EPS = 1e-9


def cycles(fills):
    """Normalize partial executions and split a reversal's commission pro rata."""
    qty = 0.
    legs = []
    for r in fills.sort_values("time",kind="stable").itertuples():
        t,q,p,fee = r.time,float(r.delta),float(r.price),float(r.fee)
        if not q or p<=0 or not all(map(math.isfinite,[p,q,fee])):
            raise ValueError("bad fill")
        if hasattr(r,"pos_before") and (abs(qty-r.pos_before)>EPS or abs(qty+q-r.pos_after)>EPS):
            raise ValueError("discontinuous position")
        after = qty+q
        pnl = getattr(r,"realized",None)
        if qty*after<0 and abs(after)>EPS:
            part = fee*abs(qty/q)
            yield legs+[(t,-qty,p,part,pnl)],True
            legs = [(t,after,p,fee-part,0. if pnl is not None else None)]
        else:
            legs.append((t,q,p,fee,pnl))
            if abs(after)<EPS:
                yield legs,True
                legs = []
                after = 0.
        qty = after
    if legs:
        yield legs,False


def environment(hourly):
    """Lagged thresholds; compare the latest closed 4h observation with its own past."""
    close = hourly.close.resample("4h",closed="right",label="right").last().loc[:hourly.index[-1]]
    er = close.diff(14).abs()/close.diff().abs().rolling(14).sum().replace(0,np.nan)
    vol = close.pct_change(fill_method=None).rolling(14).std()
    return pd.DataFrame(dict(er=er,vol=vol,vol_base=vol.shift().rolling(180).median()))


def carry_series(px,rates):
    valid = rates.funding_rate.loc[px.index[0]:px.index[-1]]
    mark = px.close.reindex(valid.index)
    if mark.isna().any() or not valid.notna().all():
        raise ValueError("missing settlement mark")
    return (-mark*valid).cumsum()


def describe(legs, closed, px, env, carry, horizon):
    t0,q0,p0,_,_ = legs[0]
    side = 1 if q0>0 else -1
    end = legs[-1][0] if closed else horizon
    qty = cash = fees = funding = peak = 0.
    best = worst = p0
    complete = px is not None
    step = px.index[1]-px.index[0] if complete else None
    for i,(t,q,p,fee,_) in enumerate(legs):
        cash -= q*p
        qty += q
        fees += fee
        stop = legs[i+1][0] if i+1<len(legs) else end
        peak = max(peak,cash+qty*p)
        best,worst = max(best,p),min(worst,p)
        if carry is not None and stop>t:
            a,b = carry.index.searchsorted([t,stop])
            funding += qty*((carry.iloc[b-1] if b else 0.)-(carry.iloc[a-1] if a else 0.))
        if px is not None and stop>t:
            # Include only bars fully inside this constant-quantity leg.
            a,b = px.index.searchsorted(t+step),px.index.searchsorted(stop,side="right")
            if t<px.index[0]-step or stop>px.index[-1] or b-a < int((stop-t)/step)-1:
                complete = False
            if b>a:
                high,low = px.high.iloc[a:b].max(),px.low.iloc[a:b].min()
                best,worst = max(best,high),min(worst,low)
                peak = max(peak,cash+qty*(high if qty>0 else low))
    gross = sum(x[4] for x in legs) if legs[0][4] is not None else cash
    if not closed and legs[0][4] is None:
        gross += qty*px.close.asof(end)
    mfe = side*((best if side>0 else worst)/p0-1)*100
    mae = side*((worst if side>0 else best)/p0-1)*100
    er = vol = np.nan
    trend = volatility = "unknown"
    if env is not None:
        j = env.index.searchsorted(t0,side="right")-1
        if j>=0 and t0-env.index[j]<4*H:
            er,vol,base = env.iloc[j]
            if np.isfinite(er):
                trend = "trend" if er>=.5 else "range" if er<=.25 else "mixed"
            if np.isfinite(base):
                volatility = "high" if vol>=base else "low"
    recovered = np.nan
    if closed and complete and end+24*H<=px.index[-1]:
        follow = px.close.loc[end+step:end+24*H]
        if len(follow):
            recovered = float(((follow-p0)*side>=0).any())
    return dict(entry=t0,exit=end if closed else None,closed=closed,year=t0.year,side=side,
                price=p0,exit_price=legs[-1][2] if closed else None,legs=len(legs),
                fees=fees,gross=gross,funding=funding,net=gross-fees+funding,
                hours=(end-t0)/H,er=er,trend=trend,vol=vol,volatility=volatility,
                mfe=mfe if complete else np.nan,mae=mae if complete else np.nan,
                peak=peak if complete else np.nan,giveback=max(0,peak-gross) if complete and closed else np.nan,
                capture=100*gross/peak if complete and closed and peak>EPS and gross>0 else np.nan,
                recovered24=recovered)


def summary(df):
    x = df.net
    loss = -x[x<0].sum()
    n = len(x)
    top = max(1,math.ceil(n*.05))
    losers = df.loc[(x<0)&(df.gross<0),"recovered24"].dropna()
    return dict(n=n,net=x.sum(),gross=df.gross.sum(),fees=df.fees.sum(),funding=df.funding.sum(),
                win=100*(x>0).mean(),expectancy=x.mean(),pf=x[x>0].sum()/loss if loss else None,
                mfe=df.mfe.median(),mae=df.mae.median(),capture=df.capture.median(),
                giveback=df.giveback.mean(),recovery_n=len(losers),recovery_pct=100*losers.mean(),
                gross_to_loss=int(((df.gross>0)&(x<=0)).sum()),no_top5=x.sum()-x.nlargest(top).sum(),
                no_best_year=x.sum()-df.groupby("year").net.sum().max(),
                stress=x.sum()-df.fees.sum()-df.slip.sum())
