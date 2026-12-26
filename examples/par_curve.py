"""Build a curve from par swap rates, reprice the swaps and get the rate delta. The rates are made up."""

import datetime as dt

from gs_quant.instrument import IRSwap
from gs_quant.risk import IRDeltaParallel, IRFwdRate

import quantkit_local as qk

rates = {"3m": 0.0405, "1y": 0.039, "2y": 0.037, "5y": 0.037, "10y": 0.039, "30y": 0.041}
market = qk.MarketData(curves={"USD": qk.ParCurve(rates)})

with qk.local_pricing(market, date=dt.date(2026, 12, 23)):
    for tenor, rate in rates.items():
        par = IRSwap("Pay", tenor, "USD").calc(IRFwdRate)
        print(f"{tenor:>4}  quote {rate:.4%}  par rate {par:.4f}%")

    swap = IRSwap("Pay", "10y", "USD", notional_amount=10_000_000, fixed_rate=0.039)
    print("delta, 1bp on every quote:", swap.calc(IRDeltaParallel))
