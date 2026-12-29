"""The trading rules. Everything is computed from data up to and including a day's
close; orders are then placed at the NEXT day's open (no look-ahead).

Idea: in a rising market, strong stocks that dip for a few days tend to bounce.
  BUY  when  Nifty > its 200-day average            (market is healthy)
        and  stock close > SMA200 and SMA50 > SMA200 (stock is in an uptrend)
        and  RSI(3) < 20                             (short pullback)
       If there are more candidates than free slots, prefer the highest 6-month return.
  SELL when  RSI(3) > 70  or  close > SMA5   (bounce happened)
        or   close < entry - 3 x ATR         (stop loss)
        or   held for 10 trading days        (time stop)
"""
import numpy as np
import pandas as pd

from config import StrategyParams


def sma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n).mean()


def rsi(close: pd.Series, n: int) -> pd.Series:
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))


def atr(df: pd.DataFrame, n: int) -> pd.Series:
    pc = df["close"].shift(1)
    tr = pd.concat([df["high"] - df["low"], (df["high"] - pc).abs(),
                    (df["low"] - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def signals(df: pd.DataFrame, p: StrategyParams) -> pd.DataFrame:
    """Per-stock signal table indexed by date."""
    c = df["close"]
    out = pd.DataFrame(index=df.index)
    out["open"] = df["open"]
    out["close"] = c
    out["atr"] = atr(df, p.atr_period)
    r = rsi(c, p.rsi_period)
    slow, fast = sma(c, p.trend_slow), sma(c, p.trend_fast)
    out["entry"] = (c > slow) & (fast > slow) & (r < p.rsi_entry)
    out["exit"] = (r > p.rsi_exit) | (c > sma(c, p.exit_sma))
    out["score"] = c / c.shift(p.momentum_days) - 1
    return out


def regime_ok(index_df: pd.DataFrame, p: StrategyParams) -> pd.Series:
    """True on days when new buys are allowed."""
    c = index_df["close"]
    return c > sma(c, p.regime_sma)


def build_panels(data: dict, index_df: pd.DataFrame, p: StrategyParams) -> dict:
    """Wide tables (rows = dates, columns = symbols) used by backtest and live runner."""
    sig = {s: signals(df, p) for s, df in data.items()}
    dates = index_df.index
    panel = {k: pd.DataFrame({s: t[k] for s, t in sig.items()}).reindex(dates)
             for k in ["open", "close", "atr", "score"]}
    for k in ["entry", "exit"]:
        panel[k] = (pd.DataFrame({s: t[k] for s, t in sig.items()})
                    .reindex(dates).fillna(False).astype(bool))
    panel["regime"] = regime_ok(index_df, p).reindex(dates).fillna(False).astype(bool)
    return panel


def position_size(equity: float, price: float, atr_value: float, cash: float, sp, pp) -> int:
    """Shares to buy so that a stop-out costs about `risk_per_trade` of equity."""
    if not (price > 0 and atr_value > 0):
        return 0
    by_risk = equity * pp.risk_per_trade / (sp.stop_atr_mult * atr_value)
    by_cap = equity * pp.max_position_pct / price
    by_cash = cash * 0.995 / price  # keep a little room for charges
    return max(int(min(by_risk, by_cap, by_cash)), 0)
