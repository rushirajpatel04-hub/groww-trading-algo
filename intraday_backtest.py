"""Intraday ORB backtest on Groww 15-minute candles (2020 onwards), with MIS charges.

    python intraday_backtest.py --demo     # self-test on random data, no login needed
    python intraday_backtest.py            # downloads Groww candles (needs your API login)
    python intraday_backtest.py --sweep    # + stability checks (unseen period, nearby settings)
"""
import argparse
import copy
import itertools
import os
from datetime import time as dtime

import numpy as np
import pandas as pd

from backtest import metrics, yearly_returns
from config import INTRADAY_UNIVERSE, IntradayConfig, IntradayCosts
from intraday_strategy import daily_trend, find_signal, simulate_day

MARKET_OPEN, MARKET_CLOSE = dtime(9, 15), dtime(15, 30)


# ---------------------------------------------------------------- data
def load_groww(cfg: IntradayConfig) -> dict:
    from groww_client import cached_candles, connect
    groww = connect()
    data = {}
    for s in INTRADAY_UNIVERSE:
        print(f"  downloading {s} ...", flush=True)
        df = cached_candles(groww, s, cfg.start, cfg.data_dir, cfg.strategy.interval_min)
        if len(df) > 1000:
            data[s] = df
        else:
            print(f"  ! skipping {s}: only {len(df)} candles")
    return data


def synthetic_intraday(n_stocks=15, years=2, seed=11) -> dict:
    """Random 15-min candles. ONLY for checking the code runs - says nothing about markets."""
    rng = np.random.default_rng(seed)
    days = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=252 * years)
    slots = pd.timedelta_range("09:15:00", "15:15:00", freq="15min")
    idx = pd.DatetimeIndex([d + t for d in days for t in slots])
    nb, nd = len(slots), len(days)
    mkt = rng.normal(0, 0.002, (nd, nb))
    data = {}
    for k in range(n_stocks):
        r = 0.8 * mkt + rng.normal(0, 0.0025, (nd, nb))
        r[:, 0] += rng.normal(0.0003, 0.008, nd)      # overnight gap
        close = rng.uniform(200, 3000) * np.exp(np.cumsum(r.ravel()))
        open_ = np.r_[close[0], close[:-1]] * np.exp(rng.normal(0, 0.0005, close.size))
        wig = np.abs(rng.normal(0, 0.0015, close.size))
        data[f"SYN{k:02d}"] = pd.DataFrame({
            "open": open_, "close": close,
            "high": np.maximum(open_, close) * (1 + wig),
            "low": np.minimum(open_, close) * (1 - wig),
            "volume": rng.integers(5_000, 500_000, close.size).astype(float)}, index=idx)
    return data


# ---------------------------------------------------------------- engine
def charges(value: float, side: str, c: IntradayCosts) -> float:
    brokerage = min(max(value * c.brokerage_pct, c.brokerage_min), c.brokerage_max)
    exch, sebi = value * c.exchange_pct, value * c.sebi_pct
    gst = (brokerage + exch + sebi) * c.gst_pct
    stt = value * c.stt_sell_pct if side == "SELL" else 0.0
    stamp = value * c.stamp_buy_pct if side == "BUY" else 0.0
    return brokerage + exch + sebi + gst + stt + stamp


def candidate_trades(data: dict, cfg: IntradayConfig) -> pd.DataFrame:
    """Every trade the rules would take, per stock per day (before position limits)."""
    p, rows = cfg.strategy, []
    for sym, df in data.items():
        df = df[(df.index.time >= MARKET_OPEN) & (df.index.time < MARKET_CLOSE)]
        trend = daily_trend(df, p.trend_days)
        for d, day in df.groupby(df.index.date):
            sig = find_signal(day, p, trend.get(pd.Timestamp(d), 0.0))
            if sig is None:
                continue
            t = simulate_day(day, sig, p, cfg.portfolio.slippage)
            if t:
                rows.append(dict(symbol=sym, date=pd.Timestamp(d), **t))
    return pd.DataFrame(rows)


def run(cands: pd.DataFrame, all_dates, cfg: IntradayConfig, start=None, end=None):
    """Apply position limits, sizing and charges. Returns (daily equity, trades)."""
    pp, cc = cfg.portfolio, cfg.costs
    dates = pd.DatetimeIndex(sorted(set(all_dates)))
    if start is not None:
        dates = dates[dates >= start]
    if end is not None:
        dates = dates[dates < end]
    by_day = {d: g.sort_values("signal_time").head(pp.max_trades_per_day)
              for d, g in cands.groupby("date")} if len(cands) else {}
    equity, curve, done = pp.initial_capital, [], []
    for d in dates:
        day_pnl = 0.0
        for t in (by_day[d].itertuples() if d in by_day else []):
            risk_ps = abs(t.entry - t.stop)
            qty = int(min(equity * pp.risk_per_trade / risk_ps,
                          equity * pp.leverage / pp.max_trades_per_day / t.entry))
            if qty < 1:
                continue
            buy_px, sell_px = (t.entry, t.exit) if t.side > 0 else (t.exit, t.entry)
            fees = charges(buy_px * qty, "BUY", cc) + charges(sell_px * qty, "SELL", cc)
            pnl = (sell_px - buy_px) * qty - fees
            day_pnl += pnl
            done.append(dict(date=d, symbol=t.symbol, side="LONG" if t.side > 0 else "SHORT",
                             entry_time=t.entry_time, exit_time=t.exit_time, qty=qty,
                             entry=round(t.entry, 2), exit=round(t.exit, 2), fees=round(fees, 2),
                             pnl=round(pnl, 2), ret=pnl / (t.entry * qty), reason=t.reason,
                             days=1))
        equity += day_pnl
        curve.append(equity)
    return pd.Series(curve, index=dates, name="equity"), pd.DataFrame(done)


# ---------------------------------------------------------------- output
def report(eq, trades, cfg, title):
    m = metrics(eq, trades, cfg.risk_free_rate)
    m.pop("Avg hold (days)", None)
    print(f"\n=== {title}: {eq.index[0].date()} -> {eq.index[-1].date()} ===")
    for k, v in m.items():
        print(f"{k:22}{v:>14}")
    print("\nYear-by-year returns %:\n" + yearly_returns(eq).to_string())
    if len(trades):
        print(f"\nTotal charges paid: Rs {trades.fees.sum():,.0f}  "
              f"(gross P&L before charges: Rs {(trades.pnl + trades.fees).sum():,.0f})")
        print("\nBy side:\n" + trades.groupby("side").pnl.agg(["count", "sum", "mean"]).round(0).to_string())
        print("\nExit reasons:\n" + trades.groupby("reason").pnl.agg(["count", "sum"]).round(0).to_string())
    os.makedirs(cfg.results_dir, exist_ok=True)
    eq.to_csv(os.path.join(cfg.results_dir, "equity_curve.csv"))
    trades.to_csv(os.path.join(cfg.results_dir, "trades.csv"), index=False)
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        fig, ax = plt.subplots(2, 1, figsize=(11, 7), sharex=True, height_ratios=[3, 1])
        ax[0].plot(eq); ax[0].set_title(title + " - equity (Rs)")
        ax[1].fill_between(eq.index, (eq / eq.cummax() - 1) * 100, 0, alpha=0.5)
        ax[1].set_title("Drawdown %")
        fig.tight_layout(); fig.savefig(os.path.join(cfg.results_dir, "equity.png"), dpi=120)
        print(f"\nSaved equity_curve.csv, trades.csv, equity.png in ./{cfg.results_dir}/")
    except ImportError:
        pass
    return m


KEYS = ["CAGR %", "Max drawdown %", "Sharpe", "Trades", "Win rate %", "Profit factor"]


def sweep(data, all_dates, cfg):
    cands = candidate_trades(data, cfg)
    cut = sorted(set(all_dates))[int(len(set(all_dates)) * 0.7)]
    rows = {}
    for name, (a, b) in {"Full period": (None, None), "First 70%": (None, cut),
                         "Last 30% (unseen)": (cut, None)}.items():
        e, t = run(cands, all_dates, cfg, a, b)
        rows[name] = {k: metrics(e, t, cfg.risk_free_rate).get(k) for k in KEYS}
    print("\n=== Split test ===\n" + pd.DataFrame(rows).T.to_string())

    grid = {"or_bars": [1, 2], "reward_risk": [1.5, 2.0, 3.0],
            "use_vwap": [True, False], "use_trend": [True, False]}
    out = []
    for combo in itertools.product(*grid.values()):
        c = copy.deepcopy(cfg)
        for k, v in zip(grid, combo):
            setattr(c.strategy, k, v)
        e, t = run(candidate_trades(data, c), all_dates, c)
        out.append({**dict(zip(grid, combo)), **{k: metrics(e, t, c.risk_free_rate).get(k) for k in KEYS}})
    df = pd.DataFrame(out)
    print(f"\n=== Parameter sweep ({len(df)} nearby settings) ===\n" + df.to_string(index=False))
    print(f"\nProfitable settings: {(df['CAGR %'] > 0).mean() * 100:.0f}%   "
          f"CAGR min/median/max: {df['CAGR %'].min():.2f} / {df['CAGR %'].median():.2f} / {df['CAGR %'].max():.2f}")
    print("Stable = most settings profitable and the unseen 30% looks like the first 70%.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--sweep", action="store_true")
    ap.add_argument("--capital", type=float, help="capital in rupees (default: config.py)")
    args = ap.parse_args()
    cfg = IntradayConfig()
    if args.capital:
        cfg.portfolio.initial_capital = args.capital
    if args.demo:
        print("DEMO MODE: random prices - checks the code only, not the strategy.")
        data = synthetic_intraday()
    else:
        data = load_groww(cfg)
    all_dates = sorted({pd.Timestamp(d) for df in data.values() for d in set(df.index.date)})
    cands = candidate_trades(data, cfg)
    eq, trades = run(cands, all_dates, cfg)
    report(eq, trades, cfg, "Intraday ORB" + (" (DEMO DATA)" if args.demo else ""))
    if args.sweep:
        sweep(data, all_dates, cfg)
