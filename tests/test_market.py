import copy
import datetime as dt
import pickle
from math import exp, inf, nan

import pandas as pd
import pytest
import QuantLib as ql
from conftest import DATE
from gs_quant.instrument import EqOption, IRSwap
from gs_quant.markets import CloseMarket, HistoricalPricingContext, PricingContext
from gs_quant.risk import Price

import quantkit_local as qk
from quantkit_local.pricers import curve_handle

MONDAY, TUESDAY = dt.date(2026, 12, 21), dt.date(2026, 12, 22)
CURVES = {
    "sloped": {1: 0.02, 10: 0.04},
    "negative": {1: -0.005, 10: 0.002},
    "inverted": {0.25: 0.09, 2: 0.05, 30: 0.01},
    "extreme": {0.1: 0.8, 1: -0.1, 50: 0.3},
    "flat": {1: 0.03},
}


def quotes(spot, **kwargs):
    return qk.MarketData(
        equities={"SPX": qk.EquityQuote(spot, 0.2)}, curves={"USD": qk.Curve.flat(0.03)}, **kwargs
    )


def option():
    return EqOption("SPX", dt.date(2027, 6, 18), 100, "Call")


# Curves


@pytest.mark.parametrize(
    ("years", "rate"), [(0.1, 0.02), (1, 0.02), (5.5, 0.03), (10, 0.04), (20, 0.04), (30, 0.04)]
)
def test_zero_rates_are_flat_beyond_both_ends(years, rate):
    handle = curve_handle(qk.Curve(CURVES["sloped"]), DATE)
    assert handle.zeroRate(years, ql.Continuous).rate() == pytest.approx(
        rate, abs=2e-6
    )  # maturities are whole days


@pytest.mark.parametrize("zeros", CURVES.values(), ids=CURVES)
def test_discounts_zeros_and_forwards_agree(zeros):
    curve = qk.Curve(zeros)
    handle, start = curve_handle(curve, DATE), ql.Date(DATE.day, DATE.month, DATE.year)
    days = [1, 7, 36, 37, 365, 366, 1000, 3650, 3651, 7300, 18250, 25000]

    def by_hand(day):
        return exp(-curve.zero_rate(day) * day / 365)

    for day in days:
        assert handle.discount(start + day) == pytest.approx(by_hand(day), rel=1e-12)
    for a, b in zip(days, days[1:], strict=False):
        forward = handle.forwardRate(start + a, start + b, ql.Actual365Fixed(), ql.Continuous).rate()
        assert exp(-forward * (b - a) / 365) == pytest.approx(by_hand(b) / by_hand(a), rel=1e-12)


@pytest.mark.parametrize("years", [30, 20])  # the 20-year swap ends on a Saturday
def test_long_swap_on_a_ten_year_curve(years):
    """Beyond the last maturity the zero rate is 4%, so the swap can be valued by hand."""
    market = qk.MarketData(curves={"GBP": qk.Curve(CURVES["sloped"])})
    with qk.local_pricing(market, date=DATE):
        swap = IRSwap("Receive", f"{years}y", "GBP", notional_amount=1.0, fixed_rate=0.05)
        swap.resolve()
        price = swap.calc(Price)
    calendar = ql.UnitedKingdom()
    start = ql.Date(DATE.day, DATE.month, DATE.year)
    dates = [calendar.adjust(start + ql.Period(i, ql.Years), ql.ModifiedFollowing) for i in range(years + 1)]
    curve = market.curve("GBP")
    discounts = [exp(-curve.zero_rate(d - start) * (d - start) / 365) for d in dates]
    fixed = sum(0.05 * (b - a) / 365 * df for a, b, df in zip(dates, dates[1:], discounts[1:], strict=False))
    assert price == pytest.approx(fixed - (1 - discounts[-1]), abs=1e-9)


@pytest.mark.parametrize(
    "zeros",
    [
        {},
        {0: 0.02},
        {-1: 0.02},
        {nan: 0.02},
        {inf: 0.02},
        {500: 0.02},
        {1: nan},
        {1: inf},
        {0.001: 0.1, 0.002: 0.2},
    ],
)
def test_invalid_curves(zeros):
    with pytest.raises(ValueError):
        qk.Curve(zeros)


# Quotes and snapshots


@pytest.mark.parametrize(
    "build",
    [
        lambda: qk.EquityQuote(0, 0.2),
        lambda: qk.EquityQuote(nan, 0.2),
        lambda: qk.EquityQuote(100, 0),
        lambda: qk.EquityQuote(100, inf),
        lambda: qk.EquityQuote(100, 0.2, nan),
        lambda: qk.EquityQuote(100, 0.2, currency="GBp"),
        lambda: qk.FxQuote(-1.0),
        lambda: qk.FxQuote(1.0, 0.0),
        lambda: qk.Fixings({DATE: nan}),
        lambda: qk.MarketData(fx={"EUR": qk.FxQuote(1.0)}),
        lambda: qk.MarketData(fx={"eurusd": qk.FxQuote(1.0)}),
        lambda: qk.MarketData(fx={"USDUSD": qk.FxQuote(1.0)}),
        lambda: qk.MarketData(fx={"EURUSD": qk.FxQuote(1.1), "USDEUR": qk.FxQuote(0.5)}),
        lambda: qk.MarketData(curves={"usd": qk.Curve.flat(0.03)}),
        lambda: qk.MarketHistory({}),
        lambda: qk.MarketHistory({DATE: quotes(100)}, max_age_days=-1),
        lambda: qk.MarketHistory({MONDAY: quotes(100, as_of=TUESDAY)}),
        lambda: qk.MarketHistory({DATE: quotes(100), pd.Timestamp(DATE): quotes(150)}),
    ],
)
def test_invalid_market_data(build):
    with pytest.raises(ValueError):
        build()


def test_negative_rates_and_yields_are_allowed():
    qk.Curve({1: -0.01})
    qk.EquityQuote(100, 0.2, -0.01)
    qk.Fixings({DATE: -0.005})


def test_snapshots_cannot_change():
    zeros, curves = {1: 0.02}, {}
    curves["USD"] = curve = qk.Curve(zeros)
    market = qk.MarketData(curves=curves)
    zeros[1] = 0.5
    curves.clear()
    assert market.curve("USD").zeros == {1: 0.02}
    for change in (lambda: curve.zeros.update({1: 0.5}), lambda: market.curves.pop("USD")):
        with pytest.raises(TypeError, match="cannot be changed"):
            change()
    with pytest.raises(TypeError):
        market.curves["USD"] = curve
    assert pickle.loads(pickle.dumps(market)) == copy.deepcopy(market) == market


def test_fx_rate_either_way_round(market):
    assert market.fx_rate("USD", "JPY") == 150
    assert market.fx_rate("JPY", "USD") == 1 / 150
    assert market.fx_rate("USD", "USD") == 1
    with pytest.raises(qk.MarketDataError, match="EURJPY"):
        market.fx_rate("EUR", "JPY")


# Dates


def test_explicit_market_date_is_used():
    history = qk.MarketHistory({MONDAY: quotes(100.0), TUESDAY: quotes(150.0)})
    prices = {}
    with qk.local_pricing(history):
        for market_date in (MONDAY, TUESDAY):
            with PricingContext(TUESDAY, market=CloseMarket(market_date, check=False)):
                prices[market_date] = option().calc(Price)
    for market_date, spot in ((MONDAY, 100.0), (TUESDAY, 150.0)):
        with qk.local_pricing(quotes(spot), date=TUESDAY):
            assert prices[market_date].result() == option().calc(Price)


def test_market_later_than_the_pricing_date_is_refused():
    with qk.local_pricing(quotes(100.0)), pytest.raises(qk.UnsupportedError, match="later market"):
        with PricingContext(MONDAY, market=CloseMarket(TUESDAY, check=False)):
            option().calc(Price)


def test_snapshot_from_after_the_market_date_is_refused():
    with qk.local_pricing(quotes(100.0, as_of=TUESDAY), date=TUESDAY):
        option().calc(Price)
    with qk.local_pricing(quotes(100.0, as_of=TUESDAY), date=MONDAY):
        with pytest.raises(qk.MarketDataError, match="after 2026-12-21"):
            option().calc(Price)


def test_default_market_date_is_the_one_gs_quant_chooses():
    """Usually the previous close, but it depends on the time in London. A given date is always used."""
    today = dt.date.today()
    days = [today - dt.timedelta(days=i) for i in range(6)]
    history = qk.MarketHistory({day: quotes(100.0 + 10 * i) for i, day in enumerate(days)})
    call = EqOption("SPX", today + dt.timedelta(days=200), 100, "Call")
    with qk.local_pricing(history):
        with PricingContext(today) as context:
            chosen, default = context.market.date, call.calc(Price)
        with PricingContext(today, market=CloseMarket(chosen, check=False)):
            explicit = call.calc(Price)
    assert default.result() == explicit.result()
    with qk.local_pricing(history, date=today):
        given = call.calc(Price)
    with qk.local_pricing(quotes(100.0), date=today):
        assert given == call.calc(Price)


def test_weekend_uses_friday():
    friday, saturday = dt.date(2026, 12, 18), dt.date(2026, 12, 19)
    with qk.local_pricing(qk.MarketHistory({friday: quotes(100.0)}), date=saturday):
        weekend = option().calc(Price)
    with qk.local_pricing(quotes(100.0), date=saturday):
        assert weekend == option().calc(Price)


def test_pricing_date_a_few_days_ahead(market):
    ahead = dt.date.today() + dt.timedelta(days=3)
    with qk.local_pricing(market, date=ahead):
        assert EqOption("SPX", ahead, 4000, "Call").calc(Price) == 1000


def test_timestamps():
    stamps = [pd.Timestamp(MONDAY), pd.Timestamp(TUESDAY)]
    history = qk.MarketHistory({stamps[0]: quotes(100.0), stamps[1]: quotes(150.0)})
    with qk.local_pricing(history):
        with HistoricalPricingContext(dates=stamps):
            series = option().calc(Price)
    with qk.local_pricing(history, date=stamps[1]):
        assert series.result().iloc[1] == option().calc(Price)


# Past overnight rates


def seasoned(**kwargs):
    terms = dict(effective_date=dt.date(2026, 12, 1), fixed_rate=0.0, notional_amount=1e6)
    return IRSwap("Pay", dt.date(2027, 6, 1), "USD", **{**terms, **kwargs})


def fixing_days(end=TUESDAY):
    calendar, day = ql.UnitedStates(ql.UnitedStates.SOFR), dt.date(2026, 12, 1)
    while day < end:
        if calendar.isBusinessDay(ql.Date(day.day, day.month, day.year)):
            yield day
        day += dt.timedelta(days=1)


def test_supplied_fixings_against_compounding_by_hand():
    rates = {day: 0.05 + i * 1e-4 for i, day in enumerate(fixing_days())}
    market = quotes(100.0, fixings={"USD": qk.Fixings(rates)})
    with qk.local_pricing(market, date=TUESDAY):
        price = seasoned().calc(Price)
    days = [*rates, TUESDAY]
    growth = 1.0
    for day, following in zip(days, days[1:], strict=False):
        growth *= 1 + rates[day] * (following - day).days / 360
    end, paid = ((d - TUESDAY).days / 365 for d in (dt.date(2027, 6, 1), dt.date(2027, 6, 3)))
    assert price == pytest.approx(1e6 * (growth * exp(0.03 * end) - 1) * exp(-0.03 * paid), rel=1e-9)


def test_missing_fixing_is_an_error():
    rates = dict.fromkeys(fixing_days(), 0.05)
    del rates[dt.date(2026, 12, 8)]
    with qk.local_pricing(quotes(100.0, fixings={"USD": qk.Fixings(rates)}), date=TUESDAY):
        with pytest.raises(qk.MarketDataError, match="2026-12-08"):
            seasoned().calc(Price)


def test_fixings_not_known_at_the_market_date_are_ignored():
    """With Monday's market, the rate for Monday, published on Tuesday, must not be used."""
    rates = dict.fromkeys(fixing_days(), 0.05)
    prices = []
    for last in (0.05, 0.99):
        market = quotes(100.0, fixings={"USD": qk.Fixings({**rates, MONDAY: last})})
        with qk.local_pricing(market):
            with PricingContext(TUESDAY, market=CloseMarket(MONDAY, check=False)):
                prices.append(seasoned().calc(Price))
    assert prices[0].result() == prices[1].result()


def test_implied_fixings_do_not_look_past_the_market_date():
    days = list(fixing_days(dt.date(2026, 12, 19)))
    prices = []
    for later_rate in (0.03, 0.50):
        snapshots = {day: quotes(100.0) for day in days}
        snapshots |= {MONDAY: quotes(100.0).with_curve("USD", qk.Curve.flat(later_rate))}
        with qk.local_pricing(qk.MarketHistory(snapshots)):
            with PricingContext(TUESDAY, market=CloseMarket(days[-1], check=False)):
                prices.append(seasoned().calc(Price))
    assert prices[0].result() == prices[1].result()
