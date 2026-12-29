"""Live intraday ORB runner for Groww. Start it before 9:30 AM IST on a trading day and
leave it running until it stops itself after square-off (15:00).

    python intraday_live.py           # PAPER mode: real prices, NO orders sent (default)
    python intraday_live.py --live    # REAL MIS orders in your Groww account

What it does every 15 minutes (9:30 -> 13:30):
  - downloads today's completed 15-min candles for each stock in INTRADAY_UNIVERSE
  - if the candle that just closed is a breakout signal -> MIS market entry
    + a stop-loss (SL-M) order at the other side of the opening range
Every ~20 seconds: checks prices; if the target is hit -> cancels the stop and exits.
At 15:00 (or if you create a file named STOP): cancels stops, exits everything.

Safety: max trades per day, daily loss limit, paper mode by default, all actions logged
to intraday_log.csv. Your PC clock must be on Indian time and the PC must stay awake.
"""
import argparse
import csv
import os
import time
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from config import INTRADAY_UNIVERSE, IntradayConfig
from groww_client import candles, connect
from intraday_strategy import _t, find_signal

LOG_FILE = "intraday_log.csv"
TICK = 0.05


def now_ist() -> datetime:
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None)
    except Exception:            # tz database missing -> trust the PC clock
        return datetime.now()


def tick(x: float) -> float:
    return round(round(x / TICK) * TICK, 2)


class Runner:
    def __init__(self, groww, cfg: IntradayConfig, live: bool, symbols=None, clock=now_ist):
        self.g, self.cfg, self.live, self.clock = groww, cfg, live, clock
        self.p, self.pp = cfg.strategy, cfg.portfolio
        self.symbols = symbols or INTRADAY_UNIVERSE
        self.trend = {}
        self.done = set()        # symbols already traded / signalled today
        self.open = {}           # symbol -> position dict
        self.realised = 0.0
        self.trades_today = 0
        self.halted = False
        self.last_scan = None
        self.n = 0

    # ------------------------------------------------------------ helpers
    def log(self, **row):
        row = {"time": self.clock().strftime("%Y-%m-%d %H:%M:%S"),
               "mode": "LIVE" if self.live else "PAPER", **row}
        print("  " + "  ".join(f"{k}={v}" for k, v in row.items()), flush=True)
        new = not os.path.exists(LOG_FILE)
        with open(LOG_FILE, "a", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["time", "mode", "event", "symbol", "side", "qty",
                                              "price", "stop", "target", "pnl", "info"],
                               extrasaction="ignore")
            if new:
                w.writeheader()
            w.writerow(row)

    def ltp(self, syms) -> dict:
        out = {}
        syms = list(syms)
        for i in range(0, len(syms), 50):
            part = tuple(f"NSE_{s}" for s in syms[i:i + 50])
            try:
                r = self.g.get_ltp(segment=self.g.SEGMENT_CASH,
                                   exchange_trading_symbols=part if len(part) > 1 else part[0])
                out.update({k[4:]: float(v) for k, v in (r or {}).items()})
            except Exception as e:
                print(f"  ! LTP failed: {e}")
        return out

    def order(self, symbol, side, qty, order_type="MARKET", trigger=None):
        """side: 'BUY' / 'SELL'. Returns groww_order_id (or a paper id)."""
        self.n += 1
        ref = f"ORB{self.clock():%y%m%d}-{self.n:03d}{side[0]}"
        if not self.live:
            return f"PAPER-{ref}"
        g = self.g
        kw = dict(trading_symbol=symbol, quantity=int(qty), validity=g.VALIDITY_DAY,
                  exchange=g.EXCHANGE_NSE, segment=g.SEGMENT_CASH, product=g.PRODUCT_MIS,
                  transaction_type=g.TRANSACTION_TYPE_BUY if side == "BUY" else g.TRANSACTION_TYPE_SELL,
                  order_reference_id=ref)
        if order_type == "SLM":
            kw.update(order_type=g.ORDER_TYPE_STOP_LOSS_MARKET, trigger_price=tick(trigger))
        else:
            kw.update(order_type=g.ORDER_TYPE_MARKET)
        r = g.place_order(**kw) or {}
        if r.get("order_status") in ("REJECTED", "FAILED"):
            raise RuntimeError(f"{side} {symbol} rejected: {r.get('remark')}")
        return r.get("groww_order_id")

    def order_status(self, oid) -> str:
        if not self.live:
            return ""
        try:
            return (self.g.get_order_status(groww_order_id=oid, segment=self.g.SEGMENT_CASH) or {}) \
                .get("order_status", "")
        except Exception:
            return ""

    def cancel(self, oid):
        if self.live and oid:
            try:
                self.g.cancel_order(segment=self.g.SEGMENT_CASH, groww_order_id=oid)
            except Exception as e:
                print(f"  ! cancel {oid} failed: {e}")

    # ------------------------------------------------------------ setup
    def load_trend(self):
        """+1 / -1 per symbol from completed daily closes vs their 20-day average."""
        today = self.clock().date()
        for s in self.symbols:
            try:
                d = candles(self.g, s, datetime.combine(today - timedelta(days=60), _t("09:00")),
                            datetime.combine(today, _t("09:00")), 1440)
                c = d["close"][d.index.date < today]
                if len(c) >= self.p.trend_days:
                    self.trend[s] = float(np.sign(c.iloc[-1] - c.iloc[-self.p.trend_days:].mean()))
            except Exception as e:
                print(f"  ! trend {s}: {e}")
        print(f"Trend: {sum(v > 0 for v in self.trend.values())} up, "
              f"{sum(v < 0 for v in self.trend.values())} down, {len(self.symbols) - len(self.trend)} unknown")

    # ------------------------------------------------------------ the loop body
    def today_candles(self, s, now):
        start = datetime.combine(now.date(), _t("09:15"))
        df = candles(self.g, s, start, now, self.p.interval_min)
        bar = timedelta(minutes=self.p.interval_min)
        return df[(df.index >= start) & (df.index + bar <= now)]   # completed candles only

    def scan(self, now):
        """Look for a breakout on the candle that just closed."""
        if self.halted or now.time() >= _t(self.p.entry_cutoff):
            return
        for s in self.symbols:
            if s in self.done or self.trades_today >= self.pp.max_trades_per_day:
                continue
            day = self.today_candles(s, now)
            sig = find_signal(day, self.p, self.trend.get(s, 0.0))
            if sig is None:
                continue
            self.done.add(s)                      # one signal per stock per day
            if sig.bar != len(day) - 1:
                continue                          # an older signal we missed - skip it
            self.enter(s, sig, day)

    def enter(self, s, sig, day):
        px = self.ltp([s]).get(s) or float(day["close"].iloc[-1])
        risk = (px - sig.stop) * sig.side
        if risk <= 0:
            self.log(event="skip", symbol=s, info="price already beyond stop")
            return
        cap = self.pp.initial_capital
        qty = int(min(cap * self.pp.risk_per_trade / risk,
                      cap * self.pp.leverage / self.pp.max_trades_per_day / px))
        if qty < 1:
            return
        side = "BUY" if sig.side > 0 else "SELL"
        exit_side = "SELL" if side == "BUY" else "BUY"
        try:
            oid = self.order(s, side, qty)
        except Exception as e:
            self.log(event="error", symbol=s, side=side, info=str(e))
            return
        try:
            sl_id = self.order(s, exit_side, qty, "SLM", sig.stop)
        except Exception as e:      # no protective stop -> get out immediately
            self.log(event="error", symbol=s, info=f"stop order failed ({e}) - exiting")
            self.order(s, exit_side, qty)
            return
        target = px + sig.side * self.p.reward_risk * risk
        self.open[s] = dict(side=sig.side, qty=qty, entry=px, stop=sig.stop, target=target,
                            order_id=oid, sl_id=sl_id)
        self.trades_today += 1
        self.log(event="entry", symbol=s, side=side, qty=qty, price=round(px, 2),
                 stop=tick(sig.stop), target=round(target, 2), info=oid)

    def close(self, s, price, reason):
        pos = self.open.pop(s)
        if reason != "stop":
            self.cancel(pos["sl_id"])
            self.order(s, "SELL" if pos["side"] > 0 else "BUY", pos["qty"])
        pnl = (price - pos["entry"]) * pos["side"] * pos["qty"]
        self.realised += pnl
        self.log(event="exit", symbol=s, side=reason, qty=pos["qty"], price=round(price, 2),
                 pnl=round(pnl, 2))

    def monitor(self, now):
        if not self.open:
            return
        prices = self.ltp(self.open)
        for s, pos in list(self.open.items()):
            px = prices.get(s)
            if px is None:
                continue
            st = self.order_status(pos["sl_id"])
            if st in ("EXECUTED", "COMPLETED") or (not self.live and (px - pos["stop"]) * pos["side"] <= 0):
                self.close(s, pos["stop"], "stop")
            elif (px - pos["target"]) * pos["side"] >= 0:
                self.close(s, px, "target")
        unreal = sum((prices.get(s, p["entry"]) - p["entry"]) * p["side"] * p["qty"]
                     for s, p in self.open.items())
        if not self.halted and self.realised + unreal <= -self.pp.daily_loss_limit * self.pp.initial_capital:
            self.halted = True
            self.log(event="halt", info="daily loss limit hit - no new trades today")

    def square_off(self, why="square-off time"):
        prices = self.ltp(self.open) if self.open else {}
        for s in list(self.open):
            self.close(s, prices.get(s, self.open[s]["entry"]), "squareoff")
        self.log(event="done", pnl=round(self.realised, 2),
                 info=f"{why}; {self.trades_today} trades")

    def step(self, now):
        """One tick of the loop. Returns False when the day is finished."""
        if os.path.exists("STOP"):
            self.square_off("STOP file found")
            return False
        if now.time() >= _t(self.p.square_off):
            self.square_off()
            return False
        bar = self.p.interval_min
        first_scan = datetime.combine(now.date(), _t("09:15")) + timedelta(minutes=bar * self.p.or_bars)
        slot = now.replace(minute=now.minute - now.minute % bar, second=0, microsecond=0)
        if now >= first_scan + timedelta(seconds=15) and slot != self.last_scan \
                and now >= slot + timedelta(seconds=15):
            self.last_scan = slot
            self.scan(now)
        self.monitor(now)
        return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true", help="send real orders")
    ap.add_argument("--capital", type=float, help="capital in rupees (default: config.py)")
    args = ap.parse_args()
    cfg = IntradayConfig()
    if args.capital:
        cfg.portfolio.initial_capital = args.capital
    if os.path.exists("STOP"):
        raise SystemExit("STOP file found - delete it to trade.")
    print(f"Intraday ORB - {'LIVE ORDERS' if args.live else 'PAPER mode (no orders sent)'}"
          f" - capital Rs {cfg.portfolio.initial_capital:,.0f}")
    r = Runner(connect(), cfg, args.live)
    now = r.clock()
    if now.weekday() >= 5 or now.time() >= _t(cfg.strategy.square_off):
        raise SystemExit("Market is closed now. Start this before 9:30 AM on a trading day.")
    r.load_trend()
    while r.step(r.clock()):
        time.sleep(20)


if __name__ == "__main__":
    main()
