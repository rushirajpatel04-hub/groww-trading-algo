"""Stability checks - run this BEFORE trusting the backtest.

    python robustness.py          (add --demo to self-test without internet)

1. Split test: the same fixed rules on the first ~70% of history and the last ~30%.
   A strategy that only works in one half is not stable.
2. Parameter sweep: nudge the settings. A robust strategy stays profitable across
   most nearby settings; a curve-fitted one works only at a single magic value.
   Do NOT simply pick the best row - that is exactly how over-fitting happens.
"""
import argparse
import copy
import itertools

import pandas as pd

from backtest import load, metrics, run
from config import Config
from strategy import build_panels

KEYS = ["CAGR %", "Max drawdown %", "Sharpe", "Trades", "Win rate %", "Profit factor"]

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true")
    args = ap.parse_args()
    cfg = Config()
    data, index_df = load(cfg, args.demo)

    # --- 1. split test ---------------------------------------------------------
    panel = build_panels(data, index_df, cfg.strategy)
    eq, trades = run(panel, cfg)
    cut = eq.index[int(len(eq) * 0.7)]
    rows = {}
    for name, (a, b) in {"Full period": (None, None), "First 70%": (None, cut),
                         "Last 30% (unseen)": (cut, None)}.items():
        e, t = run(panel, cfg, a, b)
        m = metrics(e, t, cfg.risk_free_rate)
        rows[name] = {k: m.get(k) for k in KEYS}
    print("\n=== 1. Split test ===")
    print(pd.DataFrame(rows).T.to_string())

    # --- 2. parameter sweep ----------------------------------------------------
    grid = {"rsi_entry": [15, 20, 25, 30], "max_hold_days": [5, 10, 15],
            "stop_atr_mult": [2.0, 3.0, 4.0]}
    out = []
    for combo in itertools.product(*grid.values()):
        c = copy.deepcopy(cfg)
        for k, v in zip(grid, combo):
            setattr(c.strategy, k, v)
        e, t = run(build_panels(data, index_df, c.strategy), c)
        m = metrics(e, t, c.risk_free_rate)
        out.append({**dict(zip(grid, combo)), **{k: m.get(k) for k in KEYS}})
    df = pd.DataFrame(out)
    print("\n=== 2. Parameter sweep (36 nearby settings) ===")
    print(df.to_string(index=False))
    print(f"\nProfitable settings : {(df['CAGR %'] > 0).mean() * 100:.0f}%")
    print(f"CAGR  min / median / max : {df['CAGR %'].min()} / {df['CAGR %'].median():.2f} / {df['CAGR %'].max()}")
    print(f"MaxDD worst / median     : {df['Max drawdown %'].min()} / {df['Max drawdown %'].median():.2f}")
    print("Stable = most settings profitable and min/median/max close together.")
