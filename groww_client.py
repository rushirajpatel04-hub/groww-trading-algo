"""Groww login + candle download, shared by the swing and intraday scripts.

Login reads environment variables (never write keys into the code):
    GROWW_ACCESS_TOKEN                      or
    GROWW_API_KEY + GROWW_API_SECRET        (approve the key on Groww each day)  or
    GROWW_TOTP_TOKEN + GROWW_TOTP_SECRET    (needs: pip install pyotp)
"""
import os
import time
from datetime import datetime, timedelta

import pandas as pd

COLS = ["open", "high", "low", "close", "volume"]
# Max days of candles Groww returns per request, by interval in minutes
_MAX_DAYS = {1: 29, 2: 29, 3: 29, 5: 29, 10: 89, 15: 89, 30: 89, 60: 179, 240: 179, 1440: 179}
_CONST = {1: "MIN_1", 2: "MIN_2", 3: "MIN_3", 5: "MIN_5", 10: "MIN_10", 15: "MIN_15",
          30: "MIN_30", 60: "HOUR_1", 240: "HOUR_4", 1440: "DAY"}


def connect():
    from growwapi import GrowwAPI
    env = os.environ
    if env.get("GROWW_ACCESS_TOKEN"):
        token = env["GROWW_ACCESS_TOKEN"]
    elif env.get("GROWW_API_KEY") and env.get("GROWW_API_SECRET"):
        token = GrowwAPI.get_access_token(api_key=env["GROWW_API_KEY"], secret=env["GROWW_API_SECRET"])
    elif env.get("GROWW_TOTP_TOKEN") and env.get("GROWW_TOTP_SECRET"):
        import pyotp
        totp = pyotp.TOTP(env["GROWW_TOTP_SECRET"]).now()
        token = GrowwAPI.get_access_token(api_key=env["GROWW_TOTP_TOKEN"], totp=totp)
    else:
        raise SystemExit("No Groww credentials in environment variables (see groww_client.py).")
    return GrowwAPI(token)


def _to_frame(candles) -> pd.DataFrame:
    """Groww candle = [timestamp, open, high, low, close, volume, open_interest]."""
    if not candles:
        return pd.DataFrame(columns=COLS)
    df = pd.DataFrame([c[:6] for c in candles], columns=["ts"] + COLS)
    ts = df["ts"]
    if pd.api.types.is_numeric_dtype(ts):            # epoch seconds (UTC) -> IST
        idx = pd.to_datetime(ts, unit="s", utc=True).dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)
    else:                                            # "2025-09-24T10:30:00" (IST)
        idx = pd.to_datetime(ts.astype(str).str.replace("T", " "))
        if getattr(idx.dt, "tz", None) is not None:
            idx = idx.dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)
    df.index = pd.DatetimeIndex(idx, name="time")
    df = df[COLS].astype(float)
    return df[~df.index.duplicated()].sort_index()


def candles(groww, symbol: str, start: datetime, end: datetime, interval_min: int = 15) -> pd.DataFrame:
    """Candles between start and end, split into requests Groww allows."""
    const = getattr(groww, "CANDLE_INTERVAL_" + _CONST[interval_min])
    step = timedelta(days=_MAX_DAYS[interval_min])
    parts, a = [], start
    while a < end:
        b = min(a + step, end)
        for attempt in range(3):
            try:
                resp = groww.get_historical_candles(
                    exchange=groww.EXCHANGE_NSE, segment=groww.SEGMENT_CASH,
                    groww_symbol=f"NSE-{symbol}",
                    start_time=a.strftime("%Y-%m-%d %H:%M:%S"),
                    end_time=b.strftime("%Y-%m-%d %H:%M:%S"),
                    candle_interval=const)
                parts.append(_to_frame((resp or {}).get("candles")))
                break
            except Exception as e:
                if attempt == 2:
                    print(f"  ! {symbol} {a.date()}..{b.date()}: {e}")
                time.sleep(1.5 * (attempt + 1))
        time.sleep(0.25)   # stay well inside Groww's rate limits
        a = b + timedelta(seconds=1)
    if not parts:
        return pd.DataFrame(columns=COLS)
    df = pd.concat(parts)
    return df[~df.index.duplicated()].sort_index()


def cached_candles(groww, symbol, start: str, data_dir: str, interval_min: int = 15) -> pd.DataFrame:
    """Download once, then only fetch the new days on later runs."""
    os.makedirs(data_dir, exist_ok=True)
    path = os.path.join(data_dir, f"{symbol.replace('&', '_')}_{interval_min}m.csv")
    old = pd.read_csv(path, index_col=0, parse_dates=True) if os.path.exists(path) else None
    a = (old.index[-1] + timedelta(minutes=1)) if old is not None and len(old) else pd.Timestamp(start + " 09:00:00")
    new = candles(groww, symbol, a.to_pydatetime(), datetime.now(), interval_min)
    df = pd.concat([old, new]) if old is not None else new
    df = df[~df.index.duplicated()].sort_index()
    df.to_csv(path)
    return df
