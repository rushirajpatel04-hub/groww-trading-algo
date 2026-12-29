"""Portfolio backtest with Groww charges and slippage.

    python backtest.py            # 10-year backtest on real NSE data (needs internet)
    python backtest.py --demo     # self-test on synthetic data (no internet)
    python backtest.py --refresh  # re-download prices
"""
import argparse
import os

import numpy as np
import pandas as pd

import data as datamod
from config import Config, CostParams, UNIVERSE, INDEX_SYMBOL
from strategy import build_panels, position_size


def charges(value: float, side: str, c: CostParams) -> float:
    """All-in cost in rupees of one delivery order of `value` rupees."""
    brokerage = min(max(value * c.brokerage_pct, c.brokerage_min), c.brokerage_max)
    exch = value * c.exchange_pct
    sebi = value * c.sebi_pct
    dp = c.dp_charge if side == "SELL" else 0.0
    gst = (brokerage + exch + sebi + dp) * c.gst_pct
    stamp = value * c.stamp_pct if side == "BUY" else 0.0
    return brokerage + exch + sebi + dp + gst + stamp + value * c.stt_pct


def run(panel: dict, cfg: Config, start=None, end=None):
    """Simulate day by day. Returns (equity Series, trades DataFrame)."""
    sp, pp, cp = cfg.strategy, cfg.portfolio, cfg.costs
    dates = panel["close"].index
    warm = max(sp.trend_slow, sp.momentum_days, sp.regime_sma) + 5
    dates = dates[warm:]
    if start:
        dates = dates[dates >= pd.Timestamp(start)]
    if end:
        dates = dates[dates <= pd.Timestamp(end)]

    O, C, A, S = panel["open"], panel["close"], panel["atr"], panel["score"]
    cash = pp.initial_capital
    equity_prev = cash
    pos = {}            # symbol -> dict(qty, entry, stop, days, entry_date, cost)
    to_sell, to_buy = [], []   # orders decided at yesterday's close
    eq_curve, trades = [], []

    for d in dates:
        o, c = O.loc[d], C.loc[d]

        # 1) Fill yesterday's orders at today's open (sells first, to free cash)
        for s in list(to_sell):
            px = o.get(s)
            if s in pos and pd.notna(px):
                p = pos.pop(s)
                px *= 1 - pp.slippage
                value = px * p["qty"]
                fee = charges(value, "SELL", cp)
                cash += value - fee
                pnl = value - fee - p["qty"] * p["entry"] - p["cost"]
                trades.append(dict(symbol=s, entry_date=p["entry_date"], exit_date=d,
                                   qty=p["qty"], entry=p["entry"], exit=px, pnl=pnl,
                                   ret=pnl / (p["qty"] * p["entry"]), days=p["days"],
                                   reason=p["reason"]))
                to_sell.remove(s)
        for s, atr_v in to_buy:
            px = o.get(s)
            if pd.isna(px) or s in pos or len(pos) >= pp.max_positions:
                continue
            px *= 1 + pp.slippage
            qty = position_size(equity_prev, px, atr_v, cash, sp, pp)
            if qty < 1:
                continue
            fee = charges(px * qty, "BUY", cp)
            cash -= px * qty + fee
            pos[s] = dict(qty=qty, entry=px, stop=px - sp.stop_atr_mult * atr_v, days=0,
                          entry_date=d, cost=fee, reason="")
        to_buy = []

        # 2) Mark to market at the close
        last = {s: (c[s] if pd.notna(c.get(s)) else p["entry"]) for s, p in pos.items()}
        equity = cash + sum(p["qty"] * last[s] for s, p in pos.items())
        eq_curve.append(equity)
        equity_prev = equity

        # 3) Decide tomorrow's orders from today's close
        for s, p in pos.items():
            if s in to_sell:
                continue
            p["days"] += 1
            if last[s] <= p["stop"]:
                p["reason"] = "stop"
            elif panel["exit"].at[d, s]:
                p["reason"] = "target"
            elif p["days"] >= sp.max_hold_days:
                p["reason"] = "time"
            else:
                continue
            to_sell.append(s)
        free = pp.max_positions - (len(pos) - len(to_sell))
        if free > 0 and panel["regime"].at[d]:
            row = panel["entry"].loc[d]
            cands = [s for s in row.index[row] if s not in pos and pd.notna(S.at[d, s])
                     and pd.notna(A.at[d, s])]
            cands.sort(key=lambda s: S.at[d, s], reverse=True)
            to_buy = [(s, A.at[d, s]) for s in cands[:free]]

    return pd.Series(eq_curve, index=dates, name="equity"), pd.DataFrame(trades)


def metrics(eq: pd.Series, trades: pd.DataFrame, rf: float = 0.06) -> dict:
    years = (eq.index[-1] - eq.index[0]).days / 365.25
    rets = eq.pct_change().dropna()
    dd = eq / eq.cummax() - 1
    cagr = (eq.iloc[-1] / eq.iloc[0]) ** (1 / years) - 1 if years > 0 else np.nan
    vol = rets.std() * np.sqrt(252)
    m = {
        "Final equity": round(eq.iloc[-1]),
        "CAGR %": round(cagr * 100, 2),
        "Max drawdown %": round(dd.min() * 100, 2),
        "Volatility %": round(vol * 100, 2),
        "Sharpe": round((rets.mean() * 252 - rf) / vol, 2) if vol > 0 else np.nan,
        "CAGR / MaxDD": round(cagr / abs(dd.min()), 2) if dd.min() < 0 else np.nan,
        "Trades": len(trades),
    }
    if len(trades):
        wins, losses = trades.pnl[trades.pnl > 0], trades.pnl[trades.pnl <= 0]
        m["Win rate %"] = round(len(wins) / len(trades) * 100, 1)
        m["Profit factor"] = round(wins.sum() / abs(losses.sum()), 2) if losses.sum() else np.nan
        m["Avg trade %"] = round(trades.ret.mean() * 100, 2)
        m["Avg hold (days)"] = round(trades.days.mean(), 1)
    return m


def yearly_returns(eq: pd.Series) -> pd.Series:
    y = eq.groupby(eq.index.year).last()
    first = eq.groupby(eq.index.year).first()
    prev = y.shift(1).fillna(first.iloc[0])
    return ((y / prev - 1) * 100).round(1)


def report(eq, trades, index_df, cfg, title="Backtest"):
    bench = index_df["close"].reindex(eq.index).ffill()
    bench = bench / bench.iloc[0] * eq.iloc[0]
    m, b = metrics(eq, trades, cfg.risk_free_rate), metrics(bench, pd.DataFrame(), cfg.risk_free_rate)
    print(f"\n=== {title}: {eq.index[0].date()} -> {eq.index[-1].date()} ===")
    print(f"{'':22}{'Strategy':>14}{'Nifty buy&hold':>16}")
    for k in m:
        print(f"{k:22}{m[k]:>14}{b.get(k, ''):>16}")
    yr = pd.DataFrame({"Strategy %": yearly_returns(eq), "Nifty %": yearly_returns(bench)})
    print("\nYear-by-year returns:\n" + yr.to_string())
    if len(trades):
        print("\nExit reasons:\n" + trades.groupby("reason").pnl.agg(["count", "sum"]).round(0).to_string())

    os.makedirs(cfg.results_dir, exist_ok=True)
    pd.DataFrame({"strategy": eq, "nifty": bench}).to_csv(os.path.join(cfg.results_dir, "equity_curve.csv"))
    trades.to_csv(os.path.join(cfg.results_dir, "trades.csv"), index=False)
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        fig, ax = plt.subplots(2, 1, figsize=(11, 7), sharex=True, height_ratios=[3, 1])
        ax[0].plot(eq, label="Strategy"); ax[0].plot(bench, label="Nifty 50 buy & hold")
        ax[0].set_yscale("log"); ax[0].legend(); ax[0].set_title(title + " - equity (Rs, log scale)")
        ax[1].fill_between(eq.index, (eq / eq.cummax() - 1) * 100, 0, alpha=0.5)
        ax[1].set_title("Drawdown %")
        fig.tight_layout(); fig.savefig(os.path.join(cfg.results_dir, "equity.png"), dpi=120)
        print(f"\nSaved equity_curve.csv, trades.csv, equity.png in ./{cfg.results_dir}/")
    except ImportError:
        print("\n(matplotlib not installed - skipped the chart)")
    return m


def load(cfg: Config, demo=False, refresh=False):
    if demo:
        print("DEMO MODE: synthetic random prices - checks the code only, not the strategy.")
        return datamod.synthetic()
    return datamod.load_all(UNIVERSE, INDEX_SYMBOL, cfg.start, cfg.end, cfg.data_dir, refresh)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--refresh", action="store_true")
    args = ap.parse_args()
    cfg = Config()
    data, index_df = load(cfg, args.demo, args.refresh)
    panel = build_panels(data, index_df, cfg.strategy)
    eq, trades = run(panel, cfg)
    report(eq, trades, index_df, cfg, "Swing pullback strategy" + (" (DEMO DATA)" if args.demo else ""))
