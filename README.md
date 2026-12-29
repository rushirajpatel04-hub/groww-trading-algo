# Groww algo trading: swing + intraday (NSE stocks)

Two strategies, each with a backtester (Groww charges included), stability checks,
and a runner that places orders through the Groww Trade API:

- **Swing** (holds a few days, CNC delivery): 10-year backtest on daily candles.
- **Intraday** (opening range breakout, MIS): backtest on Groww 15-minute candles from 2020.

> Not financial advice. A backtest is not a promise: no algo is guaranteed to be
> "high earning", and you can lose money. Run it in dry-run mode first.

## Setup (in the Windsurf terminal)

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows   (Mac/Linux: source .venv/bin/activate)
pip install -r requirements.txt
```

## Run

| Command | What it does |
|---|---|
| `python backtest.py --demo` | Self-test on random data, no internet needed |
| `python backtest.py` | Downloads ~10 years of daily NSE prices and runs the backtest |
| `python robustness.py` | Stability checks: unseen-period test + 36 nearby settings |
| `python live_groww.py` | Today's orders, **dry run** (nothing is sent) |
| `python live_groww.py --live` | Places real orders on Groww |

Results go to `results/` (`equity.png`, `equity_curve.csv`, `trades.csv`).

## The strategy (see `strategy.py`)

Buy short dips in stocks that are in a long-term uptrend, only when the market is healthy.

- **Buy** (next day's open): Nifty above its 200-day average, stock above SMA200 with
  SMA50 > SMA200, and RSI(3) below 20. Strongest 6-month performers first.
- **Sell** (next day's open): RSI(3) above 70 or close above SMA5, or close below
  entry - 3 x ATR (stop), or after 10 trading days.
- **Risk**: about 1% of capital at risk per trade, max 20% in one stock, max 6 positions.

All settings are in `config.py`.

## What makes a backtest trustworthy here

- Signals use only data up to the close; orders fill at the next open, with slippage.
- Groww delivery charges are included (brokerage, STT, stamp duty, GST, DP charge).
- `robustness.py` shows whether results hold on unseen years and with nearby settings.
  Do not just pick the best row of the sweep - that is over-fitting.

Known limits (swing):

- The stock list is today's large caps applied to the past (survivorship bias), so
  results look better than what was achievable live.
- Daily candles only. The stop is checked on the close, so a gap can lose more than planned.

## Going live on Groww (swing)

1. Buy the Trading API subscription and create an API key at groww.in/trade-api.
2. Register a static IP with Groww (required for API orders under SEBI's rules since April 2026).
3. Set your keys as environment variables (see the top of `live_groww.py`).
4. Set `initial_capital` in `config.py` to the amount you allot to the algo.
5. Run `python live_groww.py` every trading day at about 9:20 AM IST. Use dry run for
   a few weeks, compare with the backtest, then add `--live` with small capital.

The runner tracks its own positions in `state.json` and assumes orders fill near the
last traded price - confirm the fills in the Groww app. To stop it, create a file named `STOP`.

## Intraday strategy (opening range breakout)

| Command | What it does |
|---|---|
| `python intraday_backtest.py --demo` | Self-test on random data, no login needed |
| `python intraday_backtest.py` | Downloads Groww 15-min candles from 2020 (needs your API login) and backtests |
| `python intraday_backtest.py --sweep` | Same + stability checks (unseen period, 24 nearby settings) |
| `python intraday_live.py` | Runs through the trading day in **paper mode** (real prices, no orders) |
| `python intraday_live.py --live` | Sends real MIS orders |

The first download takes 10-20 minutes and is cached in `data_intraday/`; later runs only
fetch new days. Results go to `results_intraday/`.

Rules (`intraday_strategy.py`, settings in `config.py` under INTRADAY):

- Opening range = high/low of the 9:15-9:30 candle. Skip the stock that day if the range
  is under 0.3% or over 2% of price.
- **Long** when a 15-min candle closes above the range high, above VWAP, and yesterday's
  close was above its 20-day average. **Short** is the mirror image. First signal only, none after 13:30.
- Enter at the next candle's open. Stop = other side of the range. Target = 2x risk.
  Everything is closed at 15:00, before Groww's own MIS auto square-off.
- About 0.5% of capital at risk per trade, max 4 trades a day, 1x leverage by default.

Intraday honesty notes:

- Charges matter much more than in swing: about Rs 50-60 per round trip, every trade.
  The backtest prints gross P&L and total charges separately so you can see this.
- The backtest uses 15-min candles. If stop and target are both touched in one candle it
  assumes the stop (conservative), and real fills can still be worse than modelled.
- 2020 onward is about 6 years, which includes the COVID crash and several regimes, but
  it is shorter than the swing test.

Running intraday live:

1. Same Groww setup as swing (API subscription, static IP, keys as environment variables).
2. Start `python intraday_live.py` before 9:30 AM IST and keep the PC awake and online
   until it stops at 15:00. Every action is written to `intraday_log.csv`.
3. Each entry places a market order plus a stop-loss (SL-M) order at Groww, so the stop
   still works if your PC or internet drops. The target and the 15:00 exit need the script
   running; if it stops, Groww's auto square-off closes MIS positions (with a fee).
4. Safety: paper mode by default, max 4 trades/day, stops new trades after a 1.5% daily
   loss, and creating a `STOP` file exits everything.
5. Paper-trade for at least a few weeks and compare with the backtest before `--live`.
