"""All settings in one place. Change values here, not inside the other files."""
from dataclasses import dataclass, field

# Large, liquid NSE stocks. NOTE: this is TODAY's large-cap list applied to the past,
# which flatters a backtest (survivorship bias). Treat results as optimistic.
UNIVERSE = [
    "RELIANCE", "TCS", "HDFCBANK", "ICICIBANK", "INFY", "HINDUNILVR", "ITC", "SBIN",
    "BHARTIARTL", "KOTAKBANK", "LT", "AXISBANK", "ASIANPAINT", "MARUTI", "SUNPHARMA",
    "TITAN", "ULTRACEMCO", "BAJFINANCE", "WIPRO", "HCLTECH", "NTPC", "POWERGRID",
    "ONGC", "TATASTEEL", "JSWSTEEL", "M&M", "NESTLEIND", "TECHM", "DRREDDY", "CIPLA",
    "GRASIM", "HEROMOTOCO", "BAJAJ-AUTO", "EICHERMOT", "BRITANNIA", "ADANIPORTS",
    "COALINDIA", "INDUSINDBK", "HINDALCO", "TATACONSUM", "DIVISLAB", "APOLLOHOSP",
    "BPCL", "BAJAJFINSV", "TRENT", "BEL", "SHRIRAMFIN",
]
INDEX_SYMBOL = "^NSEI"  # Nifty 50 on Yahoo Finance, used as market filter + benchmark


@dataclass
class StrategyParams:
    """Swing strategy: buy short pullbacks inside long-term uptrends."""
    trend_fast: int = 50        # stock must have SMA(fast) > SMA(slow) ...
    trend_slow: int = 200       # ... and close > SMA(slow)
    rsi_period: int = 3
    rsi_entry: float = 20.0     # buy when RSI drops below this (a pullback)
    rsi_exit: float = 70.0      # sell when RSI recovers above this
    exit_sma: int = 5           # ... or when close is back above this short SMA
    max_hold_days: int = 10     # time stop (trading days)
    atr_period: int = 14
    stop_atr_mult: float = 3.0  # stop = entry - mult * ATR (checked on daily close)
    momentum_days: int = 126    # 6-month return, used to rank candidates
    regime_sma: int = 200       # no new buys when Nifty closes below this SMA


@dataclass
class PortfolioParams:
    initial_capital: float = 500_000.0
    max_positions: int = 6
    risk_per_trade: float = 0.01     # lose at most ~1% of equity if the stop is hit
    max_position_pct: float = 0.20   # never more than 20% of equity in one stock
    slippage: float = 0.0005         # 0.05% worse than the open price, each side


@dataclass
class CostParams:
    """Groww equity-delivery charges (as published Nov 2026 - re-check groww.in/pricing)."""
    brokerage_pct: float = 0.001     # 0.1% of order value ...
    brokerage_max: float = 20.0      # ... capped at Rs 20
    brokerage_min: float = 5.0       # ... minimum Rs 5
    stt_pct: float = 0.001           # 0.1% on buy and sell (delivery)
    exchange_pct: float = 0.0000297  # NSE transaction charge
    sebi_pct: float = 0.000001
    stamp_pct: float = 0.00015       # buy side only
    gst_pct: float = 0.18            # on brokerage + exchange + SEBI + DP
    dp_charge: float = 20.0          # per sell order


@dataclass
class Config:
    start: str = "2016-01-01"   # indicators need ~1 year warm-up, trading starts after
    end: str = ""               # empty = today
    data_dir: str = "data"
    results_dir: str = "results"
    risk_free_rate: float = 0.06
    strategy: StrategyParams = field(default_factory=StrategyParams)
    portfolio: PortfolioParams = field(default_factory=PortfolioParams)
    costs: CostParams = field(default_factory=CostParams)


# ----------------------------------------------------------------------------
# INTRADAY (opening range breakout) - used by intraday_*.py
# ----------------------------------------------------------------------------
# Very liquid stocks only: intraday costs and slippage kill thin stocks.
INTRADAY_UNIVERSE = [
    "RELIANCE", "HDFCBANK", "ICICIBANK", "INFY", "TCS", "SBIN", "AXISBANK", "KOTAKBANK",
    "LT", "BHARTIARTL", "ITC", "BAJFINANCE", "TATASTEEL", "HINDALCO", "M&M", "MARUTI",
    "SUNPHARMA", "HCLTECH", "ADANIPORTS", "INDUSINDBK",
]


@dataclass
class IntradayParams:
    interval_min: int = 15        # candle size
    or_bars: int = 1              # opening range = first N candles (1 x 15 min = 9:15-9:30)
    min_or_pct: float = 0.003     # skip days whose opening range is narrower than 0.3% ...
    max_or_pct: float = 0.020     # ... or wider than 2% of price
    entry_cutoff: str = "13:30"   # no new trades after this time
    square_off: str = "15:00"     # close everything (Groww auto-squares MIS ~15:10-15:20)
    reward_risk: float = 2.0      # target = entry + 2 x (entry - stop)
    use_vwap: bool = True         # long only above VWAP, short only below
    use_trend: bool = True        # long only if yesterday's close > 20-day average, short if below
    trend_days: int = 20
    allow_short: bool = True


@dataclass
class IntradayPortfolio:
    initial_capital: float = 200_000.0
    max_trades_per_day: int = 4
    risk_per_trade: float = 0.005  # lose ~0.5% of capital if the stop is hit
    leverage: float = 1.0          # total exposure / capital. Groww MIS allows up to 5x; 1x is safer
    slippage: float = 0.0003       # 0.03% per side
    daily_loss_limit: float = 0.015  # live runner stops opening trades after -1.5% in a day


@dataclass
class IntradayCosts:
    """Groww intraday (MIS) charges - re-check groww.in/pricing."""
    brokerage_pct: float = 0.001
    brokerage_max: float = 20.0
    brokerage_min: float = 5.0
    stt_sell_pct: float = 0.00025   # 0.025% on the sell side
    exchange_pct: float = 0.0000297
    sebi_pct: float = 0.000001
    stamp_buy_pct: float = 0.00003  # 0.003% on the buy side
    gst_pct: float = 0.18


@dataclass
class IntradayConfig:
    start: str = "2020-01-01"     # Groww minute history starts in 2020
    data_dir: str = "data_intraday"
    results_dir: str = "results_intraday"
    risk_free_rate: float = 0.06
    strategy: IntradayParams = field(default_factory=IntradayParams)
    portfolio: IntradayPortfolio = field(default_factory=IntradayPortfolio)
    costs: IntradayCosts = field(default_factory=IntradayCosts)
