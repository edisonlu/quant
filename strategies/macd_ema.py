"""Closed-bar DIF zero-cross and EMA21 body confirmation, with optional retests."""

from dataclasses import dataclass

import numpy as np
import pandas as pd


def indicators(bars: pd.DataFrame, *, fast=12, slow=26) -> pd.DataFrame:
    """Input index is the candle close time. A doji cannot confirm either side."""
    frame = bars[["open", "high", "low", "close"]].copy()
    if not frame.index.is_monotonic_increasing or not frame.index.is_unique:
        raise ValueError("Candles must be in chronological order without duplicates")
    if not np.isfinite(frame.to_numpy()).all():
        raise ValueError("Missing or non-finite candle price")
    close = frame.close
    for period in (21, 55, 144):
        frame[f"ema{period}"] = close.ewm(span=period, adjust=False).mean()
    if not 1 <= fast < slow:
        raise ValueError("DIF requires 1 <= fast < slow")
    frame["dif"] = close.ewm(span=fast, adjust=False).mean() - close.ewm(span=slow, adjust=False).mean()
    frame["dea"] = frame.dif.ewm(span=9, adjust=False).mean()
    frame["cross"] = np.select(
        [(frame.dif > 0) & (frame.dif.shift() <= 0),
         (frame.dif < 0) & (frame.dif.shift() >= 0)],
        [1, -1], default=0,
    )
    top = np.maximum(frame.open, close)
    bottom = np.minimum(frame.open, close)
    length = top - bottom
    above = (top - frame.ema21).clip(lower=0, upper=length)
    below = (frame.ema21 - bottom).clip(lower=0, upper=length)
    # An exact 2/3, including round-off near the boundary, fails the strict rule.
    threshold = 2 * length + 1e-12
    frame["body"] = np.select([3 * above > threshold, 3 * below > threshold], [1, -1], default=0)
    frame["structure"] = np.select(
        [(frame.ema21 > frame.ema144) & (frame.ema55 > frame.ema144) & (close >= frame.ema144),
         (frame.ema21 < frame.ema144) & (frame.ema55 < frame.ema144) & (close <= frame.ema144)],
        [1, -1], default=0,
    )
    return frame


@dataclass
class Setup:
    side: int = 0
    confirmed: bool = False
    touching: bool = False
    touches: int = 0

    def ready(self, bar, retests: int) -> bool:
        if not self.side or self.side * bar.dif <= 0:
            return False
        if not self.confirmed:
            self.confirmed = bar.body == self.side
            return self.confirmed and retests == 0

        # A run of candles on or through EMA21 counts as one pullback.
        touching = bar.low <= bar.ema21 if self.side == 1 else bar.high >= bar.ema21
        if touching and not self.touching:
            self.touches += 1
        self.touching = touching
        recovered = self.side * (bar.close - bar.ema21) > 0
        return self.touches >= retests and bar.body == self.side and recovered


def signals(frame: pd.DataFrame, retests: int = 0, hold_144: bool = False,
            *, start: pd.Timestamp | None = None) -> pd.DataFrame:
    """Return end-of-bar targets (-1/0/+1) and an EMA144 discretionary review flag.

    A fresh cross arms one setup. The first qualifying body may occur on the
    crossing bar or later. A reverse cross cancels any pending setup. With
    hold_144, an existing trade can outlast the DIF reversal while structure holds.
    """
    if retests not in (0, 1, 2):
        raise ValueError("retests must be 0, 1 or 2")
    setup = Setup()
    position = 0
    targets = np.zeros(len(frame), dtype=np.int8)
    review = np.zeros(len(frame), dtype=bool)
    for i, bar in enumerate(frame.itertuples(index=False)):
        if i < 143 or (start is not None and frame.index[i] <= start):
            continue
        if bar.cross:
            setup = Setup(side=bar.cross)
        if position and position * bar.dif <= 0:
            if hold_144 and bar.structure == position:
                review[i] = True
            else:
                position = 0
        if not position and setup.ready(bar, retests):
            position = setup.side
            setup = Setup()
        targets[i] = position
    return pd.DataFrame({"target": targets, "review": review}, index=frame.index)
