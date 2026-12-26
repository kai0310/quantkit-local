import datetime as dt

import pytest
from gs_quant.backtests.actions import AddTradeAction
from gs_quant.backtests.generic_engine import GenericEngine
from gs_quant.backtests.strategy import Strategy
from gs_quant.backtests.triggers import PeriodicTrigger, PeriodicTriggerRequirements
from gs_quant.instrument import EqOption, IRSwap
from gs_quant.risk import Price

import quantkit_local as qk

START, END = dt.date(2026, 11, 2), dt.date(2026, 12, 18)


def history():
    days = [START + dt.timedelta(days=i) for i in range((END - START).days + 1)]
    return qk.MarketHistory(
        {
            d: qk.MarketData(
                equities={"SPX": qk.EquityQuote(5000 + 10 * i, 0.2)},
                curves={"USD": qk.Curve.flat(0.04 + i * 1e-5)},
            )
            for i, d in enumerate(days)
            if d.weekday() < 5
        }
    )


@pytest.mark.parametrize(
    "trade",
    [
        EqOption("SPX", "3m", "ATM", "Call", "European", name="call"),
        IRSwap("Pay", "5y", "USD", notional_amount=1e6, fixed_rate="ATM", name="swap"),
    ],
    ids=["option", "swap"],
)
def test_generic_engine_matches_pricing_by_hand(trade):
    """Buy on the first day and hold: the P&L is the change in price of the trade resolved on that day."""
    market = history()
    with qk.local_pricing(market):
        trigger = PeriodicTrigger(
            PeriodicTriggerRequirements(start_date=START, end_date=END, frequency="1y"), AddTradeAction(trade)
        )
        result = GenericEngine().run_backtest(
            Strategy(None, trigger), start=START, end=END, frequency="1b", show_progress=False
        )
        summary = result.result_summary
    with qk.local_pricing(market, date=START):
        bought = trade.resolve(in_place=False)
        cost = bought.calc(Price)
    with qk.local_pricing(market, date=END):
        final = bought.calc(Price)
    assert final - cost > 0
    assert summary[Price].iloc[-1] == pytest.approx(final)
    assert summary["Total"].iloc[-1] == pytest.approx(final - cost, abs=1e-6)
