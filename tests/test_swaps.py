import datetime as dt
from math import exp

import pytest
import QuantLib as ql
from conftest import DATE
from gs_quant.instrument import IRSwap
from gs_quant.risk import IRDelta, IRDeltaParallel, IRFwdRate, Price

import quantkit_local as qk


def swap(**kwargs):
    terms = dict(pay_or_receive="Pay", termination_date="10y", notional_currency="USD", notional_amount=1e7)
    return IRSwap(**{**terms, "fixed_rate": 0.035, **kwargs})


def by_hand(resolved, rate, today=DATE):
    """USD SOFR swap from discount factors: annual Act/360 fixed coupons, all paid two days in arrears."""
    calendar = ql.UnitedStates(ql.UnitedStates.SOFR)

    def df(d):
        return exp(-rate * (d - ql.Date(today.day, today.month, today.year)) / 365)

    start, end = (
        ql.Date(d.day, d.month, d.year) for d in (resolved.effective_date, resolved.termination_date)
    )
    dates = [calendar.adjust(start + ql.Period(i, ql.Years), ql.ModifiedFollowing) for i in range(10)] + [end]
    fixed = floating = 0.0
    for a, b in zip(dates, dates[1:], strict=False):
        pay = df(calendar.advance(b, 2, ql.Days))
        fixed += resolved.fixed_rate * (b - a) / 360 * pay
        floating += (df(a) / df(b) - 1) * pay
    return resolved.notional_amount * (floating - fixed)


def test_price_against_discount_factors(local):
    s = swap()
    s.resolve()
    assert s.effective_date == dt.date(2026, 12, 24)
    assert s.calc(Price) == pytest.approx(by_hand(s, 0.04), rel=1e-6)


def test_parallel_delta_against_discount_factors(local):
    s = swap()
    s.resolve()
    expected = (by_hand(s, 0.0401) - by_hand(s, 0.0399)) / 2
    assert s.calc(IRDeltaParallel) == pytest.approx(expected, rel=1e-5)
    assert s.calc(IRDelta(aggregation_level="Asset")) == pytest.approx(expected, rel=1e-5)


def test_receiver_is_the_opposite_of_payer(local):
    assert swap(pay_or_receive="Receive").calc(Price) == pytest.approx(-swap().calc(Price))


@pytest.mark.parametrize("currency", ["USD", "EUR", "GBP", "JPY"])
@pytest.mark.parametrize("rate", [None, "ATM"])
def test_par_swap_is_worth_nothing(local, currency, rate):
    s = swap(notional_currency=currency, fixed_rate=rate)
    assert s.calc(Price) == pytest.approx(0, abs=1e-4)
    assert s.calc(IRFwdRate) == pytest.approx(100 * s.resolve(in_place=False).fixed_rate)


def test_sloped_curve_par_rate_lies_between_the_zero_rates(market):
    steep = market.with_curve("USD", qk.Curve({1: 0.02, 10: 0.04}))
    with qk.local_pricing(steep, date=DATE):
        assert 3.5 < swap().calc(IRFwdRate) < 4.1


def test_seasoned_swap_uses_the_history_for_past_fixings():
    def data(rate):
        return qk.MarketData(curves={"USD": qk.Curve.flat(rate)})

    start, today = dt.date(2026, 6, 1), dt.date(2026, 12, 1)
    s = swap(effective_date=start, termination_date=dt.date(2027, 6, 1), fixed_rate=0.0)
    days = [start + dt.timedelta(days=i) for i in range((today - start).days)]
    prices = {}
    for past in (0.02, 0.06):
        history = qk.MarketHistory({**{d: data(past) for d in days}, today: data(0.04)})
        with qk.local_pricing(history, date=today):
            prices[past] = s.calc(Price)
    # half a year of accrual at each past rate, half a year at 4%
    for past, price in prices.items():
        assert price == pytest.approx(1e7 * (past * 183 + 0.04 * 182) / 365, rel=0.03)


def test_missing_history_for_past_fixings_is_an_error():
    today = dt.date(2026, 12, 1)
    history = qk.MarketHistory({today: qk.MarketData(curves={"USD": qk.Curve.flat(0.04)})})
    with qk.local_pricing(history, date=today), pytest.raises(qk.MarketDataError, match="on or before"):
        swap(effective_date=dt.date(2026, 6, 1)).calc(Price)
