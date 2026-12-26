"""Prices must not depend on what other threads, tasks or users of gs-quant and QuantLib are doing."""

import asyncio
import contextvars
import datetime as dt
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
import QuantLib as ql
from conftest import DATE
from gs_quant.errors import MqUninitialisedError, MqValueError
from gs_quant.instrument import EqOption, Instrument, IRSwap
from gs_quant.markets import HistoricalPricingContext, PricingContext
from gs_quant.markets.portfolio import Portfolio
from gs_quant.risk import EqDelta, ErrorValue, Price
from gs_quant.session import GsSession

import quantkit_local as qk

TIMEOUT = 30


def quotes(spot):
    return qk.MarketData(
        equities={"SPX": qk.EquityQuote(spot, 0.2)}, curves={"USD": qk.Curve({1: 0.02, 10: 0.04})}
    )


def option(**kwargs):
    terms = dict(
        underlier="SPX", expiration_date=dt.date(2027, 6, 18), strike_price=100, option_type="Call", name="o"
    )
    return EqOption(**{**terms, **kwargs})


BAD = option(underlier="NOPE", name="bad")


def price_alone(spot, date=DATE):
    with qk.local_pricing(quotes(spot), date=date):
        return option().calc(Price)


def run_with_timeout(function):
    """Fail instead of hanging if a gs-quant future is never completed."""
    pool = ThreadPoolExecutor(1)
    try:
        return pool.submit(function).result(timeout=TIMEOUT)
    finally:
        pool.shutdown(wait=False)


def test_threads_with_different_markets_do_not_mix():
    spots = (100.0, 150.0)
    expected = {spot: price_alone(spot) for spot in spots}
    barrier = threading.Barrier(2, timeout=TIMEOUT)

    def work(spot):
        prices = []
        for _ in range(10):
            with qk.local_pricing(quotes(spot), date=DATE):
                barrier.wait()  # both blocks are open now
                prices.append(option().calc(Price))
                barrier.wait()
        return prices

    with ThreadPoolExecutor(2) as pool:
        for spot, prices in zip(spots, pool.map(work, spots), strict=True):
            assert prices == [expected[spot]] * 10


def test_asyncio_tasks_with_different_markets_do_not_mix():
    async def main():
        both_open, first_priced = asyncio.Event(), asyncio.Event()

        async def first():
            with qk.local_pricing(quotes(100.0), date=DATE):
                await both_open.wait()
                price = option().calc(Price)
            first_priced.set()
            return price

        async def second():
            with qk.local_pricing(quotes(150.0), date=DATE):
                both_open.set()
                await first_priced.wait()
                return option().calc(Price)

        return await asyncio.wait_for(asyncio.gather(first(), second()), TIMEOUT)

    assert asyncio.run(main()) == [price_alone(100.0), price_alone(150.0)]


def test_threads_sharing_a_block_keep_its_pricing_date():
    date = dt.date(2026, 6, 18)
    expected = price_alone(100.0, date)
    with qk.local_pricing(quotes(100.0), date=date), ThreadPoolExecutor(6) as pool:
        jobs = [
            pool.submit(contextvars.copy_context().run, lambda: [option().calc(Price) for _ in range(30)])
            for _ in range(6)
        ]
        assert all(job.result(timeout=TIMEOUT) == [expected] * 30 for job in jobs)


def test_new_thread_is_outside_the_block_and_says_so(local):
    with ThreadPoolExecutor(1) as pool, pytest.raises(MqUninitialisedError):
        pool.submit(option().calc, Price).result(timeout=TIMEOUT)


def test_nested_blocks():
    with qk.local_pricing(quotes(100.0), date=DATE):
        with qk.local_pricing(quotes(150.0)):  # takes the date of the outer block
            assert option().calc(Price) == price_alone(150.0)
        assert option().calc(Price) == price_alone(100.0)


def test_block_inside_an_entered_context_gives_values_and_restores_it():
    with qk.local_pricing(quotes(100.0)), PricingContext(DATE) as outer:
        future = option().calc(Price)
        with qk.local_pricing(quotes(150.0)):
            assert option().calc(Price) == price_alone(150.0)
        assert PricingContext.current is outer
    assert future.result() == price_alone(100.0)


def test_block_inside_a_historical_context_is_refused():
    with HistoricalPricingContext(dates=[DATE]), pytest.raises(qk.UnsupportedError, match="inside"):
        with qk.local_pricing(quotes(100.0)):
            pass


def test_the_provider_cannot_be_dropped_by_replacing_the_context(local):
    with pytest.raises(MqValueError):
        PricingContext.current = PricingContext(DATE)


def test_block_leaves_the_global_provider_alone(market):
    before = Instrument.PROVIDER
    with qk.local_pricing(market):
        assert Instrument.PROVIDER is before


def test_state_is_restored_after_an_error():
    path, session = PricingContext.path, GsSession.current_is_set
    with pytest.raises(qk.MarketDataError), qk.local_pricing(quotes(100.0), date=DATE):
        BAD.calc(Price)
    assert PricingContext.path == path
    assert GsSession.current_is_set == session


def test_activate():
    def activated():
        qk.activate(quotes(100.0))
        session = GsSession.current
        with PricingContext(DATE):
            future = option().calc(Price)
        qk.activate(quotes(150.0))
        assert GsSession.current is session
        with qk.local_pricing(quotes(100.0), date=DATE):  # a block wins over activate
            inner = option().calc(Price)
        with PricingContext(DATE):
            second = option().calc(Price)
        return future.result(), inner, second.result()

    before = Instrument.PROVIDER
    try:
        prices = contextvars.Context().run(activated)
    finally:
        Instrument.PROVIDER = before
    assert prices == (price_alone(100.0), price_alone(100.0), price_alone(150.0))


def test_activate_does_not_reach_new_threads(market):
    before = Instrument.PROVIDER
    try:
        contextvars.Context().run(qk.activate, market)
        with ThreadPoolExecutor(1) as pool, pytest.raises(MqUninitialisedError):
            pool.submit(option().calc, Price).result(timeout=TIMEOUT)
    finally:
        Instrument.PROVIDER = before


def test_context_of_a_block_can_be_cloned(local):
    expected = option().calc(Price)
    with PricingContext.current.clone(use_cache=True):
        future = option().calc(Price)
    assert future.result() == expected


# Errors. gs-quant's combined futures never complete if one of their parts holds an exception.


@pytest.mark.parametrize(
    "calculate",
    [
        lambda: BAD.calc(Price),
        lambda: BAD.calc((Price, EqDelta)),
        lambda: BAD.resolve(),
        lambda: Portfolio([option(), BAD]).calc((Price, EqDelta)),
    ],
    ids=["one", "several measures", "resolve", "portfolio"],
)
def test_errors_are_raised_and_never_hang(calculate):
    def work():
        with qk.local_pricing(quotes(100.0), date=DATE):
            calculate()

    with pytest.raises(qk.MarketDataError, match="NOPE"):
        run_with_timeout(work)


def test_error_on_one_date_of_a_historical_context():
    history = qk.MarketHistory({DATE: quotes(100.0)})

    def work():
        with qk.local_pricing(history), HistoricalPricingContext(dates=[dt.date(2026, 12, 21), DATE]):
            option().calc(Price)

    with pytest.raises(qk.MarketDataError, match="2026-12-21"):
        run_with_timeout(work)


def test_the_other_results_survive_an_error():
    def work():
        futures = []
        with qk.local_pricing(quotes(100.0)):
            with pytest.raises(qk.MarketDataError), PricingContext(DATE):
                futures += [BAD.calc(Price), option().calc(Price)]
        return [future.result() for future in futures]

    bad, good = run_with_timeout(work)
    assert isinstance(bad, ErrorValue)
    assert good == price_alone(100.0)


def test_async_context(caplog):
    def work():
        with qk.local_pricing(quotes(100.0)):
            with PricingContext(DATE, is_async=True):
                good, bad = option().calc(Price), BAD.calc((Price, EqDelta))
            return good.result(timeout=TIMEOUT), bad.result(timeout=TIMEOUT)

    good, bad = run_with_timeout(work)
    assert good == price_alone(100.0)
    assert isinstance(bad[Price], ErrorValue)  # an exception would be lost on gs-quant's thread
    assert "NOPE" in caplog.text


def test_session_refuses_every_kind_of_request(local):
    session = GsSession.current
    for method in ("get", "post", "put", "delete"):
        with pytest.raises(qk.LocalPricingError):
            getattr(session.sync, method)("/x")
        with pytest.raises(qk.LocalPricingError):
            asyncio.run(getattr(session.async_, method)("/x"))

    async def websocket():
        async with session.async_.connect_websocket("/x"):
            pass

    with pytest.raises(qk.LocalPricingError):
        asyncio.run(websocket())


# QuantLib's global state


def test_quantlib_state_is_restored():
    settings = ql.Settings.instance()
    sofr, fixing_date = ql.Sofr(), ql.Date(2, 12, 2026)
    sofr.addFixing(fixing_date, 0.0123, True)
    settings.evaluationDate = ql.Date(3, 3, 2020)
    settings.includeReferenceDateEvents = settings.enforcesTodaysHistoricFixings = True
    seasoned = IRSwap("Pay", "5y", "USD", effective_date=dt.date(2026, 12, 1), fixed_rate=0.03)
    try:
        with qk.local_pricing(quotes(100.0), date=DATE):
            price = seasoned.calc(Price)
            with pytest.raises(qk.LocalPricingError, match="QuantLib"):
                option(expiration_date="900y").calc(Price)
        assert settings.evaluationDate == ql.Date(3, 3, 2020)
        assert settings.includeReferenceDateEvents and settings.enforcesTodaysHistoricFixings
        assert [sofr.timeSeries()[d] for d in sofr.timeSeries().dates()] == [0.0123]
    finally:
        sofr.clearFixings()
        settings.includeReferenceDateEvents = settings.enforcesTodaysHistoricFixings = False
        settings.resetEvaluationDate()
    # the user's settings and fixings did not change the price either
    with qk.local_pricing(quotes(100.0), date=DATE):
        assert seasoned.calc(Price) == price


def test_results_do_not_depend_on_order(market):
    trades = [
        IRSwap("Pay", "5y", "USD", effective_date=dt.date(2026, 12, 1), fixed_rate=0.03, name="a"),
        IRSwap("Pay", "5y", "USD", effective_date=dt.date(2026, 6, 1), fixed_rate=0.03, name="b"),
        option(name="c"),
    ]
    with qk.local_pricing(market, date=DATE):
        forwards = [t.calc(Price) for t in trades]
        backwards = [t.calc(Price) for t in reversed(trades)]
    assert forwards == backwards[::-1]
