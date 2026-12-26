"""Buy a one-month at-the-money call every month and roll it. The price path is random, not real data."""

import datetime as dt

import numpy as np
from gs_quant.backtests.actions import AddTradeAction
from gs_quant.backtests.generic_engine import GenericEngine
from gs_quant.backtests.strategy import Strategy
from gs_quant.backtests.triggers import PeriodicTrigger, PeriodicTriggerRequirements
from gs_quant.instrument import EqOption

import quantkit_local as qk

start, end = dt.date(2026, 1, 5), dt.date(2026, 6, 30)
days = [d for i in range((end - start).days + 1) if (d := start + dt.timedelta(days=i)).weekday() < 5]
returns = np.random.default_rng(7).normal(0.0003, 0.01, len(days))
spots = 5000 * np.exp(np.cumsum(returns))

history = qk.MarketHistory(
    {
        day: qk.MarketData(
            equities={".SPX": qk.EquityQuote(spot=float(spot), vol=0.16)},
            curves={"USD": qk.Curve.flat(0.04)},
        )
        for day, spot in zip(days, spots, strict=True)
    }
)

call = EqOption(".SPX", "1m", "ATM", "Call", "European", number_of_options=1, multiplier=100, name="call")
trigger = PeriodicTrigger(
    PeriodicTriggerRequirements(start_date=start, end_date=end, frequency="1m"), AddTradeAction(call, "1m")
)

with qk.local_pricing(history):
    result = GenericEngine().run_backtest(
        Strategy(None, trigger), start=start, end=end, frequency="1b", show_progress=False
    )
    print(result.result_summary.tail())
