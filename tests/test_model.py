"""Properties that hold for any model, and comparisons with calculations that do not use QuantLib engines."""

import datetime as dt
from math import exp, inf, log, nan, sqrt

import numpy as np
import pytest
from conftest import DATE
from gs_quant.instrument import EqOption, FXOption, IRSwap
from gs_quant.risk import (
    DollarPrice,
    EqDelta,
    EqGamma,
    EqTheta,
    EqVega,
    FXDelta,
    FXGamma,
    FXSpot,
    FXVega,
    IRDeltaParallel,
    IRFwdRate,
    Price,
)
from hypothesis import given, settings
from hypothesis import strategies as st
from scipy.stats import norm

import quantkit_local as qk

settings.register_profile("default", deadline=None, max_examples=60, derandomize=True)
settings.load_profile("default")

numbers = st.floats
spots, vols = numbers(1, 1e4), numbers(0.01, 1.5)
rates, yields = numbers(-0.02, 0.15), numbers(0, 0.08)
moneyness, days = numbers(0.5, 2.0), st.integers(1, 1500)


def quotes(spot=100.0, vol=0.2, rate=0.03, dividend=0.0):
    return qk.MarketData(
        equities={"X": qk.EquityQuote(spot, vol, dividend)}, curves={"USD": qk.Curve.flat(rate)}
    )


def option(kind, strike, days, **kwargs):
    return EqOption("X", DATE + dt.timedelta(days=days), strike, kind, **kwargs)


def fx_option(pair, days, strike, notional):
    expiry = DATE + dt.timedelta(days=days)
    return FXOption(
        pair=pair, expiration_date=expiry, strike_price=strike, option_type="Call", notional_amount=notional
    )


def calc(market, instrument, measure=Price):
    with qk.local_pricing(market, date=DATE):
        return float(instrument.calc(measure))


def bsm(sign, s, k, t, r, q, v):
    d1 = (log(s / k) + (r - q + v * v / 2) * t) / (v * sqrt(t))
    return sign * (
        s * exp(-q * t) * norm.cdf(sign * d1) - k * exp(-r * t) * norm.cdf(sign * (d1 - v * sqrt(t)))
    )


def binomial(sign, s, k, t, r, q, v, steps=2000):
    """American option on a Cox-Ross-Rubinstein tree."""
    h = t / steps
    up = exp(v * sqrt(h))
    p, discount = (exp((r - q) * h) - 1 / up) / (up - 1 / up), exp(-r * h)
    spot = s * up ** np.arange(-steps, steps + 1, 2.0)
    value = np.maximum(sign * (spot - k), 0)
    for _ in range(steps):
        spot = spot[1:] / up
        value = np.maximum(discount * (p * value[1:] + (1 - p) * value[:-1]), sign * (spot - k))
    return float(value[0])


# Properties of options


@given(spots, vols, rates, yields, moneyness, days)
def test_put_call_parity_and_bounds(spot, vol, rate, dividend, ratio, n):
    market, strike, t = quotes(spot, vol, rate, dividend), spot * ratio, n / 365
    call, put = (calc(market, option(kind, strike, n)) for kind in ("Call", "Put"))
    forward, discounted = spot * exp(-dividend * t), strike * exp(-rate * t)
    tolerance = 1e-9 * (spot + strike)
    assert call - put == pytest.approx(forward - discounted, abs=tolerance)
    assert max(forward - discounted, 0) - tolerance <= call <= forward + tolerance
    assert max(discounted - forward, 0) - tolerance <= put <= discounted + tolerance


@given(spots, vols, rates, yields, moneyness, days)
def test_prices_move_the_right_way(spot, vol, rate, dividend, ratio, n):
    strike, tolerance = spot * ratio, 1e-9 * spot
    call, put = option("Call", strike, n), option("Put", strike, n)
    base, higher_spot = quotes(spot, vol, rate, dividend), quotes(spot * 1.05, vol, rate, dividend)
    higher_vol = quotes(spot, vol * 1.1, rate, dividend)
    assert calc(higher_spot, call) >= calc(base, call) - tolerance
    assert calc(higher_spot, put) <= calc(base, put) + tolerance
    for instrument in (call, put):
        assert calc(higher_vol, instrument) >= calc(base, instrument) - tolerance
    assert calc(base, option("Call", strike * 1.05, n)) <= calc(base, call) + tolerance


@settings(max_examples=25)
@given(
    numbers(0.05, 0.8),
    rates,
    yields,
    numbers(0.7, 1.4),
    st.integers(1, 730),
    st.sampled_from(["Call", "Put"]),
)
def test_american_is_worth_at_least_european_and_exercise(vol, rate, dividend, ratio, n, kind):
    market, strike = quotes(100.0, vol, rate, dividend), 100 * ratio
    american = calc(market, option(kind, strike, n, option_style="American"))
    exercise = 100 - strike if kind == "Call" else strike - 100
    assert american >= exercise
    assert american >= calc(market, option(kind, strike, n)) - 0.01  # one basis point of spot


@given(spots, vols, rates, yields, moneyness, st.integers(5, 1500))
def test_european_greeks_match_the_formula(spot, vol, rate, dividend, ratio, n):
    market, strike, t = quotes(spot, vol, rate, dividend), spot * ratio, n / 365
    call = option("Call", strike, n)

    def value(s):
        return bsm(1, s, strike, t, rate, dividend, vol)

    d1 = (log(spot / strike) + (rate - dividend + vol * vol / 2) * t) / (vol * sqrt(t))
    vega = spot * exp(-dividend * t) * norm.pdf(d1) * sqrt(t)
    tolerance = 1e-9 * spot
    assert calc(market, call, EqVega) == pytest.approx(vega * 1e-4, rel=1e-3, abs=tolerance)
    assert calc(market, call, EqDelta) == pytest.approx(
        (value(1.01 * spot) - value(0.99 * spot)) / 2, abs=tolerance
    )
    gamma = value(1.01 * spot) - 2 * value(spot) + value(0.99 * spot)
    assert calc(market, call, EqGamma) == pytest.approx(gamma, abs=tolerance)


# Options against independent calculations


@pytest.mark.parametrize("vol", [0.0001, 0.0005, 0.001, 0.01, 0.2, 3.0])
def test_vega_at_any_vol(vol):
    """At the money forward, where vega is spot * density * sqrt(t) and does not vanish at low vol."""
    vega = 100 * norm.pdf(vol / 2) * 1e-4
    market = quotes(vol=vol, rate=0.0)
    assert calc(market, option("Call", 100, 365), EqVega) == pytest.approx(vega, rel=1e-6)


@pytest.mark.parametrize(("kind", "sign"), [("Call", 1), ("Put", -1)])
@pytest.mark.parametrize("strike", [80, 100, 120])
@pytest.mark.parametrize(("rate", "dividend"), [(0.05, 0.0), (0.02, 0.06), (-0.01, 0.0)])
def test_american_price_and_risk_against_a_tree(kind, sign, strike, rate, dividend):
    market = quotes(vol=0.3, rate=rate, dividend=dividend)
    instrument = option(kind, strike, 365, option_style="American")

    def tree(spot=100.0, vol=0.3):
        return binomial(sign, spot, strike, 1.0, rate, dividend, vol)

    assert calc(market, instrument) == pytest.approx(tree(), abs=0.01)
    assert calc(market, instrument, EqDelta) == pytest.approx((tree(101) - tree(99)) / 2, abs=0.005)
    assert calc(market, instrument, EqVega) == pytest.approx(
        (tree(vol=0.31) - tree(vol=0.29)) / 200, abs=2e-4
    )


@pytest.mark.parametrize("vol", [0.0005, 0.01])
def test_american_vega_at_low_vol(vol):
    call = option("Call", 100, 365, option_style="American")
    assert 0 <= calc(quotes(vol=vol, rate=0.0), call, EqVega) == pytest.approx(0.00399, rel=0.1)


@pytest.mark.parametrize("n", [1, 7, 178])
@pytest.mark.parametrize("vol", [0.002, 0.08])
def test_fx_greeks_near_expiry_and_at_low_vol(n, vol):
    t = n / 365
    market = qk.MarketData(
        fx={"EURUSD": qk.FxQuote(1.1, vol)}, curves={"USD": qk.Curve.flat(0.0), "EUR": qk.Curve.flat(0.0)}
    )
    call = fx_option("EURUSD", n, 1.1, 1.0)
    d1 = vol * sqrt(t) / 2
    assert calc(market, call, FXDelta) == pytest.approx(norm.cdf(d1), rel=1e-5)
    assert calc(market, call, FXGamma) == pytest.approx(norm.pdf(d1) / (1.1 * vol * sqrt(t)), rel=1e-3)
    assert calc(market, call, FXVega) == pytest.approx(1.1 * norm.pdf(d1) * sqrt(t) / 100, rel=1e-5)


def test_fx_risk_in_usd_includes_the_conversion(market):
    """The premium of a USDJPY option is in yen. Its value in dollars also moves because of the conversion."""
    call = fx_option("USDJPY", 178, 150.0, 1e6)
    yen, spot = calc(market, call), 150.0
    in_yen = calc(market, call, FXDelta(currency="local"))
    assert calc(market, call, FXDelta) == pytest.approx(in_yen / spot - yen / spot**2, rel=1e-5)
    assert calc(market, call, DollarPrice) == pytest.approx(yen / spot)
    assert calc(market, call, FXSpot) == spot


def test_risk_explains_a_small_move():
    call = option("Call", 105, 90)
    move = calc(quotes(100.5), call) - calc(quotes(), call)
    explained = 0.5 * calc(quotes(), call, EqDelta) + 0.5 * 0.5**2 * calc(quotes(), call, EqGamma)
    assert move == pytest.approx(explained, rel=1e-3)


def test_option_on_and_after_expiry():
    today, past = option("Call", 90, 0), option("Call", 90, -1)
    assert calc(quotes(), today) == 10
    assert calc(quotes(), today, EqDelta) == 1
    assert calc(quotes(), today, EqTheta) == 0  # the payoff is paid, not lost
    for measure in (Price, EqDelta, EqGamma, EqVega, EqTheta):
        assert calc(quotes(), past, measure) == 0


# Swaps


@settings(max_examples=30)
@given(
    st.dictionaries(st.sampled_from([1, 2, 5, 10, 30]), numbers(-0.02, 0.12), min_size=1),
    st.sampled_from(["USD", "EUR", "GBP", "JPY"]),
    st.integers(1, 30),
    rates,
)
def test_swap_properties(zeros, currency, years, rate):
    market = qk.MarketData(curves={currency: qk.Curve(zeros)})

    def swap(side="Pay", fixed_rate=rate, notional=1e6):
        return IRSwap(side, f"{years}y", currency, fixed_rate=fixed_rate, notional_amount=notional)

    price = calc(market, swap())
    assert calc(market, swap("Receive")) == pytest.approx(-price, abs=1e-6)
    assert calc(market, swap(notional=3e6)) == pytest.approx(3 * price, abs=1e-6)
    assert calc(market, swap(fixed_rate=rate + 0.001)) < price
    par = calc(market, swap(), IRFwdRate) / 100
    assert calc(market, swap(fixed_rate=par)) == pytest.approx(0, abs=1e-5)


@pytest.mark.parametrize("zeros", [{1: 0.02, 10: 0.04}, {1: -0.005, 10: 0.001}])
def test_parallel_delta_is_the_price_change(zeros):
    curve = qk.Curve(zeros)
    swap = IRSwap("Pay", "10y", "EUR", fixed_rate=0.02, notional_amount=1e6)

    def market(shift=0.0):
        return qk.MarketData(curves={"EUR": curve.shifted(shift)})

    expected = (calc(market(1e-4), swap) - calc(market(-1e-4), swap)) / 2
    assert calc(market(), swap, IRDeltaParallel(currency="local")) == pytest.approx(expected)


def test_past_rates_do_not_move_with_the_curve():
    """Half a year has accrued on a one-year swap. Only the rest is exposed to the curve."""
    market = qk.MarketData(curves={"USD": qk.Curve.flat(0.03)})
    whole, half = (
        IRSwap("Pay", dt.date(2027, 6, 22), "USD", effective_date=start, fixed_rate=0.03, notional_amount=1e6)
        for start in (dt.date(2026, 6, 22), DATE)
    )
    assert calc(market, whole, IRDeltaParallel) == pytest.approx(
        calc(market, half, IRDeltaParallel), rel=0.05
    )


def test_swap_after_its_end():
    market = qk.MarketData(curves={"USD": qk.Curve.flat(0.03)})

    def swap(end):
        return IRSwap(
            "Pay", end, "USD", effective_date=dt.date(2026, 6, 1), fixed_rate=0.0, notional_amount=1e6
        )

    assert calc(market, swap(dt.date(2026, 12, 21))) > 10_000  # ended yesterday, paid tomorrow
    assert calc(market, swap(dt.date(2026, 12, 11))) == 0


def test_par_rate_does_not_need_a_notional():
    market = qk.MarketData(curves={"USD": qk.Curve.flat(0.03)})
    empty, full = (IRSwap("Pay", "5y", "USD", notional_amount=n) for n in (0, 1e6))
    assert calc(market, empty) == 0
    assert calc(market, empty, IRFwdRate) == calc(market, full, IRFwdRate)


# Terms that make no sense


FX = dict(pair="EURUSD", expiration_date=DATE + dt.timedelta(days=90), strike_price=1.1, option_type="Call")
SWAP = dict(pay_or_receive="Pay", termination_date="5y", notional_currency="USD", fixed_rate=0.03)


@pytest.mark.parametrize(
    "instrument",
    [option("Call", strike, 90) for strike in (0, -1, nan, inf, "0%", "-5%", "nan", "abc")]
    + [option("Call", 100, 90, number_of_options=n) for n in (nan, inf, -inf)]
    + [option("Call", 100, 90, multiplier=n) for n in (0, -100, nan)]
    + [
        option("Binary Call", 100, 90),
        option("Call", 100, 90, option_style="Bermudan"),
        EqOption("X", None, 100, "Call"),
        EqOption("X", "900y", 100, "Call"),
        EqOption("X", "99999999999d", 100, "Call"),
        EqOption("X", DATE - dt.timedelta(days=5), "ATMF", "Call"),
    ]
    + [FXOption(**{**FX, "pair": pair}) for pair in ("USDUSD", "123456", "EURUS", None)]
    + [
        FXOption(**{**FX, "expiration_date": None}),
        FXOption(**{**FX, "notional_currency": "JPY"}),
        FXOption(**{**FX, "notional_amount": nan}),
    ]
    + [IRSwap(**{**SWAP, "fixed_rate": rate}) for rate in (nan, inf, "abc")]
    + [
        IRSwap(**SWAP, notional_amount=nan),
        IRSwap(**{**SWAP, "pay_or_receive": "Straddle"}),
        IRSwap(**{**SWAP, "termination_date": None}),
        IRSwap(**{**SWAP, "termination_date": "1000y"}),
        IRSwap(**{**SWAP, "termination_date": "0d"}),
        IRSwap(**{**SWAP, "termination_date": DATE}, effective_date=DATE + dt.timedelta(days=30)),
    ],
    ids=repr,
)
def test_invalid_terms_raise(market, instrument):
    with pytest.raises(qk.LocalPricingError):
        calc(market.with_equity("X", qk.EquityQuote(100.0, 0.2)), instrument)


def test_result_too_large_for_a_number_raises():
    with pytest.raises(qk.LocalPricingError, match="too extreme"):
        calc(quotes(1e300), option("Call", 1.0, 90, number_of_options=1e300))


def test_fx_quote_without_vol(market):
    no_vol = market.with_fx("EURUSD", qk.FxQuote(1.1))
    for measure in (Price, FXDelta, FXGamma, FXVega):
        with pytest.raises(qk.MarketDataError, match="no vol"):
            calc(no_vol, FXOption(**FX), measure)


def test_negative_quantity_is_a_short_position(market):
    long, short = (option("Call", 100, 90, number_of_options=n) for n in (1, -1))
    assert calc(quotes(), short) == -calc(quotes(), long)
