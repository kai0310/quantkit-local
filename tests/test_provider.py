import datetime as dt

import pytest
from conftest import DATE
from gs_quant.instrument import EqOption, FXOption, Instrument, IRSwap, IRSwaption
from gs_quant.markets import HistoricalPricingContext, PricingContext
from gs_quant.markets.portfolio import Portfolio
from gs_quant.risk import (
    CurveScenario,
    EqDelta,
    IRDelta,
    IRDeltaParallel,
    IRVega,
    Price,
)
from gs_quant.session import GsSession

import quantkit_local as qk


def option(**kwargs):
    terms = dict(underlier="SPX", expiration_date="6m", strike_price=5000, option_type="Call", name="option")
    return EqOption(**{**terms, **kwargs})


def swap(**kwargs):
    return IRSwap(**{**dict(pay_or_receive="Pay", termination_date="5y", notional_currency="USD"), **kwargs})


@pytest.mark.parametrize(
    ("instrument", "measure", "message"),
    [
        (IRSwaption("Pay", "5y", "USD"), Price, "IRSwaption is not supported"),
        (option(), IRVega, "risk measure"),
        (swap(), EqDelta, "does not apply"),
        (swap(), IRDelta, "IRDelta"),
        (option(), EqDelta(currency="XXX"), "no FX quote"),
        (option(premium=5.0), Price, "premium"),
        (option(strike_price="25d"), Price, "strike_price"),
        (option(strike_price=None), Price, "strike_price is required"),
        (option(expiration_date="Dec26"), Price, "cannot read"),
        (option(underlier="NOPE"), Price, "no equity quote"),
        (swap(fee=100.0), Price, "fee"),
        (swap(floating_rate_spread=0.01), Price, "floating_rate_spread"),
        (swap(fixed_rate="ATM+25"), Price, "fixed_rate"),
        (swap(notional_currency="CHF"), Price, "CHF"),
        (FXOption(pair="EUR", expiration_date="6m", strike_price=1.1, option_type="Call"), Price, "pair"),
    ],
)
def test_unsupported_requests_raise(local, instrument, measure, message):
    with pytest.raises(qk.LocalPricingError, match=message):
        instrument.calc(measure)


def test_scenarios_raise(local):
    with CurveScenario(parallel_shift=1), pytest.raises(qk.UnsupportedError, match="scenarios"):
        option().calc(Price)


def test_portfolio(local):
    book = Portfolio([option(name="a"), option(name="b", option_type="Put")])
    result = book.calc((Price, EqDelta))
    assert result["a"][Price] == pytest.approx(option().calc(Price))
    assert result[Price].aggregate() == pytest.approx(sum(o.calc(Price) for o in book))


def test_pricing_context_provider(market):
    o = option()
    with qk.local_pricing(market, date=DATE):
        expected = o.calc(Price)
    other = market.with_equity("SPX", qk.EquityQuote(6000, 0.2, 0.015))
    with qk.local_pricing(market):
        with PricingContext(DATE, provider=qk.provider(other)):
            future = o.calc(Price)
    assert future.result() > expected + 500


def test_historical_context(local):
    with HistoricalPricingContext(dt.date(2026, 12, 14), dt.date(2026, 12, 18)):
        future = option(expiration_date=dt.date(2027, 6, 18)).calc(Price)
    series = future.result()
    assert len(series) == 5
    assert series.is_monotonic_decreasing


def test_cached_results_do_not_leak_between_markets(market):
    prices = []
    for spot in (5000, 5500):
        quotes = market.with_equity("SPX", qk.EquityQuote(spot, 0.2))
        with qk.local_pricing(quotes), PricingContext(DATE, use_cache=True):
            future = option().calc(Price)
        prices.append(future.result())
    assert prices[1] > prices[0] + 100


def test_local_pricing_restores_state(market):
    before, session = Instrument.PROVIDER, GsSession.current_is_set
    with pytest.raises(ZeroDivisionError), qk.local_pricing(market, date=DATE):
        assert PricingContext.current.pricing_date == DATE
        1 / 0  # noqa: B018
    assert Instrument.PROVIDER is before
    assert GsSession.current_is_set == session
    assert PricingContext.current.pricing_date != DATE


def test_local_session_refuses_network_calls(local):
    with pytest.raises(qk.LocalPricingError, match="your own credentials"):
        GsSession.current.sync.get("/users/self")


def test_market_history_never_looks_ahead(market):
    monday = dt.date(2026, 12, 21)
    history = qk.MarketHistory({monday: market})
    assert history.at(monday + dt.timedelta(days=3)) is market
    for date in (monday - dt.timedelta(days=1), monday + dt.timedelta(days=6)):
        with pytest.raises(qk.MarketDataError):
            history.at(date)


def test_parallel_delta_sign(local):
    assert swap(notional_amount=1e6).calc(IRDeltaParallel) > 0
