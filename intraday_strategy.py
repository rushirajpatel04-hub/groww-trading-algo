"""Opening Range Breakout (ORB) on 15-minute candles. Same rules in backtest and live.

For each stock, each day:
  1. Opening range (OR) = high and low of the first 15-minute candle (9:15-9:30).
     Skip the day if the OR is narrower than 0.3% or wider than 2% of price.
  2. LONG  when a candle CLOSES above the OR high, above VWAP, and yesterday's close
     was above its 20-day average.  SHORT is the mirror image.
     Only the first signal of the day counts, and none after 13:30.
  3. Enter at the NEXT candle's open.  Stop = other side of the OR.
     Target = 2 x the risk.  Anything still open is closed at 15:00.
"""
from dataclasses import dataclass
from datetime import time as dtime

import numpy as np
import pandas as pd

from config import IntradayParams


def _t(s: str) -> dtime:
    h, m = s.split(":")
    return dtime(int(h), int(m))


@dataclass
class Signal:
    side: int          # +1 long, -1 short
    bar: int           # index of the candle that triggered the signal
    stop: float        # stop price
    or_high: float
    or_low: float


def daily_trend(df: pd.DataFrame, n: int) -> pd.Series:
    """+1 / -1 / 0 per date, known BEFORE that date's open (uses yesterday's close)."""
    close = df["close"].groupby(df.index.date).last()
    sma = close.rolling(n).mean()
    trend = np.sign(close - sma).shift(1)
    trend.index = pd.to_datetime(trend.index)
    return trend.fillna(0)


def find_signal(day: pd.DataFrame, p: IntradayParams, trend: float = 0.0):
    """First valid breakout in one day's candles (only completed candles!), or None."""
    if len(day) <= p.or_bars:
        return None
    o, h, l, c, v = (day[k].to_numpy() for k in ["open", "high", "low", "close", "volume"])
    or_high, or_low = h[:p.or_bars].max(), l[:p.or_bars].min()
    width = (or_high - or_low) / o[0]
    if not (p.min_or_pct <= width <= p.max_or_pct):
        return None
    typical = (h + l + c) / 3
    vol = np.where(v > 0, v, 1.0)
    vwap = np.cumsum(typical * vol) / np.cumsum(vol)
    cutoff = _t(p.entry_cutoff)
    times = day.index.time
    for i in range(p.or_bars, len(day)):
        if times[i] >= cutoff:
            break
        if c[i] > or_high and (not p.use_vwap or c[i] > vwap[i]) and (not p.use_trend or trend > 0):
            return Signal(+1, i, or_low, or_high, or_low)
        if p.allow_short and c[i] < or_low and (not p.use_vwap or c[i] < vwap[i]) \
                and (not p.use_trend or trend < 0):
            return Signal(-1, i, or_high, or_high, or_low)
    return None


def simulate_day(day: pd.DataFrame, sig: Signal, p: IntradayParams, slippage: float):
    """Play the trade forward on the day's candles. Returns dict or None.
    If stop and target are both touched inside one candle, assume the stop (conservative)."""
    e = sig.bar + 1
    if e >= len(day):
        return None
    o, h, l, c = (day[k].to_numpy() for k in ["open", "high", "low", "close"])
    times = day.index.time
    sq = _t(p.square_off)
    if times[e] >= sq:
        return None
    s = sig.side
    entry = o[e] * (1 + s * slippage)
    risk = (entry - sig.stop) * s
    if risk <= 0:                      # gapped through the stop already
        return None
    target = entry + s * p.reward_risk * risk
    exit_px, reason, exit_i = None, "squareoff", len(day) - 1
    for j in range(e, len(day)):
        if times[j] >= sq:
            exit_px, exit_i = o[j], j
            break
        if j > e and (o[j] - sig.stop) * s <= 0:          # opened beyond the stop
            exit_px, reason, exit_i = o[j], "stop", j
            break
        if (l[j] - sig.stop if s > 0 else sig.stop - h[j]) <= 0:
            exit_px, reason, exit_i = sig.stop, "stop", j
            break
        if (h[j] - target if s > 0 else target - l[j]) >= 0:
            exit_px, reason, exit_i = target, "target", j
            break
    if exit_px is None:
        exit_px = c[-1]
    exit_px *= 1 - s * slippage
    return dict(side=s, signal_time=day.index[sig.bar], entry_time=day.index[e],
                exit_time=day.index[exit_i], entry=entry, stop=sig.stop, target=target,
                exit=exit_px, reason=reason)
