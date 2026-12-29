"""Daily runner for Groww. Run it ONCE per trading day, a few minutes after the
market opens (about 9:20 AM IST). It uses the same rules as the backtest:
signals from yesterday's close, orders at today's open.

    python live_groww.py           # DRY RUN: only prints the orders (safe, default)
    python live_groww.py --live    # places REAL orders in your Groww account

Login (set as environment variables, never write keys into the code):
    GROWW_ACCESS_TOKEN                      or
    GROWW_API_KEY + GROWW_API_SECRET        or
    GROWW_TOTP_TOKEN + GROWW_TOTP_SECRET    (needs: pip install pyotp)

Emergency stop: create an empty file named STOP in this folder.
"""
import argparse
import json
import os
from datetime import date, datetime

import pandas as pd

import data as datamod
from config import Config, UNIVERSE, INDEX_SYMBOL
from groww_client import connect
from strategy import build_panels, position_size

STATE_FILE = "state.json"       # positions opened by this algo
LOG_FILE = "orders_log.csv"
MAX_ORDERS_PER_RUN = 12         # safety cap


def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE) as f:
            return json.load(f)
    return {"positions": {}}


def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)


def decide(panel, state, cfg):
    """Return (sells, buys) for today from the last completed daily candle."""
    sp, pp = cfg.strategy, cfg.portfolio
    d = panel["close"].index[-1]
    close, dates = panel["close"].loc[d], panel["close"].index
    pos = state["positions"]

    sells = []
    for s, p in pos.items():
        days = int((dates >= pd.Timestamp(p["entry_date"])).sum())
        c = close.get(s)
        if pd.isna(c):
            continue
        if c <= p["stop"]:
            sells.append((s, p["qty"], "stop"))
        elif s in panel["exit"].columns and panel["exit"].at[d, s]:
            sells.append((s, p["qty"], "target"))
        elif days >= sp.max_hold_days:
            sells.append((s, p["qty"], "time"))

    buys = []
    free = pp.max_positions - (len(pos) - len(sells))
    if free > 0 and panel["regime"].at[d]:
        row = panel["entry"].loc[d]
        cands = [s for s in row.index[row] if s not in pos
                 and pd.notna(panel["score"].at[d, s]) and pd.notna(panel["atr"].at[d, s])]
        cands.sort(key=lambda s: panel["score"].at[d, s], reverse=True)
        sold = {s for s, _, _ in sells}
        invested = sum(p["qty"] * p["entry"] for s, p in pos.items() if s not in sold)
        cash = pp.initial_capital - invested   # never use more than the allotted capital
        for s in cands[:free]:
            px, a = float(close[s]), float(panel["atr"].at[d, s])
            qty = position_size(pp.initial_capital, px, a, cash, sp, pp)
            if qty >= 1:
                buys.append((s, qty, px, a))
                cash -= qty * px
    return d, sells, buys


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true", help="place real orders")
    args = ap.parse_args()
    cfg = Config()

    if os.path.exists("STOP"):
        raise SystemExit("STOP file found - not trading. Delete it to resume.")

    data, index_df = datamod.load_all(UNIVERSE, INDEX_SYMBOL, cfg.start, "", cfg.data_dir, refresh=True)
    today = pd.Timestamp(date.today())
    index_df = index_df[index_df.index < today]            # only completed candles
    data = {s: df[df.index < today] for s, df in data.items()}
    panel = build_panels(data, index_df, cfg.strategy)

    state = load_state()
    d, sells, buys = decide(panel, state, cfg)
    age = (today - d).days
    print(f"\nSignals from close of {d.date()}  |  market filter: "
          f"{'ON (buys allowed)' if panel['regime'].at[d] else 'OFF (no new buys)'}")
    if age > 5:
        raise SystemExit(f"Latest candle is {age} days old - data looks stale, not trading.")
    if not sells and not buys:
        print("No orders today.")
        return
    if len(sells) + len(buys) > MAX_ORDERS_PER_RUN:
        raise SystemExit("Too many orders for one run - something looks wrong, stopping.")

    groww = connect() if args.live else None
    stamp = datetime.now().strftime("%y%m%d")
    log = []

    def send(symbol, qty, side, n):
        ref = f"SW-{stamp}-{n:03d}{side[0]}"
        if not args.live:
            print(f"  [dry run] {side:4} {qty:>5} x {symbol}")
            return "DRY-RUN", None
        resp = groww.place_order(
            trading_symbol=symbol, quantity=int(qty), validity=groww.VALIDITY_DAY,
            exchange=groww.EXCHANGE_NSE, segment=groww.SEGMENT_CASH,
            product=groww.PRODUCT_CNC, order_type=groww.ORDER_TYPE_MARKET,
            transaction_type=(groww.TRANSACTION_TYPE_BUY if side == "BUY"
                              else groww.TRANSACTION_TYPE_SELL),
            order_reference_id=ref)
        ltp = None
        try:
            ltp = float(groww.get_ltp(segment=groww.SEGMENT_CASH,
                                      exchange_trading_symbols=f"NSE_{symbol}")[f"NSE_{symbol}"])
        except Exception:
            pass
        print(f"  {side:4} {qty:>5} x {symbol}  ->  {resp.get('order_status')}  "
              f"id={resp.get('groww_order_id')}  {resp.get('remark', '')}")
        return resp.get("groww_order_id"), ltp

    n = 0
    for s, qty, reason in sells:
        n += 1
        try:
            oid, _ = send(s, qty, "SELL", n)
        except Exception as e:
            print(f"  ! SELL {s} failed: {e}")
            continue
        log.append(dict(time=datetime.now(), symbol=s, side="SELL", qty=qty, reason=reason, order_id=oid))
        if args.live:
            state["positions"].pop(s, None)
    for s, qty, px, a in buys:
        n += 1
        try:
            oid, ltp = send(s, qty, "BUY", n)
        except Exception as e:
            print(f"  ! BUY {s} failed: {e}")
            continue
        log.append(dict(time=datetime.now(), symbol=s, side="BUY", qty=qty, reason="entry", order_id=oid))
        if args.live:
            entry = ltp or px   # estimate - check the real fill price in the Groww app
            state["positions"][s] = dict(qty=int(qty), entry=entry, entry_date=str(date.today()),
                                         stop=round(entry - cfg.strategy.stop_atr_mult * a, 2))

    if args.live:
        save_state(state)
        pd.DataFrame(log).to_csv(LOG_FILE, mode="a", index=False, header=not os.path.exists(LOG_FILE))
        print(f"\nSaved {STATE_FILE} and {LOG_FILE}. Confirm the fills in the Groww app.")
    else:
        print("\nDry run only - nothing was sent. Add --live to place these orders.")


if __name__ == "__main__":
    main()
