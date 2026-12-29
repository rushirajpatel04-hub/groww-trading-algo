"""Price data: download daily candles from Yahoo Finance (cached as CSV), or make
synthetic data for a self-test. Groww's own API only has history from 2020, so
Yahoo is used for the 10-year backtest."""
import os
from datetime import date

import numpy as np
import pandas as pd

COLS = ["open", "high", "low", "close", "volume"]


def _cache_path(data_dir: str, symbol: str) -> str:
    return os.path.join(data_dir, symbol.replace("^", "_").replace("&", "_") + ".csv")


def _yahoo_ticker(symbol: str) -> str:
    return symbol if symbol.startswith("^") else f"{symbol}.NS"


def download(symbol: str, start: str, end: str, data_dir: str, refresh: bool = False):
    """Return a daily OHLCV DataFrame (adjusted for splits/dividends) or None."""
    os.makedirs(data_dir, exist_ok=True)
    path = _cache_path(data_dir, symbol)
    if os.path.exists(path) and not refresh:
        return pd.read_csv(path, index_col=0, parse_dates=True)

    import yfinance as yf  # imported here so the demo works without it

    df = yf.download(_yahoo_ticker(symbol), start=start, end=end or None,
                     auto_adjust=True, progress=False)
    if df is None or df.empty:
        return None
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df.columns = [str(c).lower() for c in df.columns]
    df = df[COLS].dropna(subset=["open", "close"])
    df.index = pd.to_datetime(df.index).tz_localize(None)
    df.index.name = "date"
    df.to_csv(path)
    return df


def load_all(symbols, index_symbol, start, end, data_dir, refresh=False):
    """Return ({symbol: df}, index_df). Symbols that fail to download are skipped."""
    end = end or date.today().isoformat()
    index_df = download(index_symbol, start, end, data_dir, refresh)
    if index_df is None:
        raise RuntimeError(f"Could not download index data for {index_symbol}")
    data = {}
    for s in symbols:
        try:
            df = download(s, start, end, data_dir, refresh)
        except Exception as e:  # network hiccup, delisted ticker, ...
            print(f"  ! {s}: {e}")
            df = None
        if df is None or len(df) < 300:
            print(f"  ! skipping {s} (no / too little data)")
            continue
        data[s] = df
    print(f"Loaded {len(data)} stocks, {index_df.index[0].date()} -> {index_df.index[-1].date()}")
    return data, index_df


def synthetic(n_stocks=30, years=10, seed=7):
    """Random-walk prices with a shared market factor. ONLY for checking that the
    code runs - results on this data say nothing about real markets."""
    rng = np.random.default_rng(seed)
    days = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=252 * years)
    n = len(days)
    market = rng.normal(0.0004, 0.010, n)

    def make(rets, start_price):
        close = start_price * np.exp(np.cumsum(rets))
        gap = rng.normal(0, 0.004, n)
        open_ = np.r_[close[0], close[:-1]] * np.exp(gap)
        spread = np.abs(rng.normal(0, 0.006, n))
        high = np.maximum(open_, close) * (1 + spread)
        low = np.minimum(open_, close) * (1 - spread)
        vol = rng.integers(1e5, 1e7, n)
        return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close,
                             "volume": vol}, index=days)

    index_df = make(market, 8000)
    data = {}
    for i in range(n_stocks):
        beta = rng.uniform(0.6, 1.4)
        rets = beta * market + rng.normal(0.0001, 0.014, n)
        data[f"SYN{i:02d}"] = make(rets, rng.uniform(100, 3000))
    return data, index_df
