"""Price an option and a swap without a Goldman Sachs account. The market data is made up."""

import datetime as dt

from gs_quant.instrument import EqOption, IRSwap
from gs_quant.risk import EqDelta, EqVega, IRDeltaParallel, Price

import quantkit_local as qk

with qk.local_pricing(qk.demo_market(), date=dt.date(2026, 12, 23)):
    option = EqOption(".SPX", "3m", "ATMF", "Call", "European", number_of_options=1, multiplier=100)
    print("option price ", option.calc(Price))
    print("delta (1%)   ", option.calc(EqDelta))
    print("vega (1bp)   ", option.calc(EqVega))

    swap = IRSwap("Pay", "10y", "USD", notional_amount=10_000_000, fixed_rate=0.035)
    print("swap price   ", swap.calc(Price))
    print("delta (1bp)  ", swap.calc(IRDeltaParallel))
