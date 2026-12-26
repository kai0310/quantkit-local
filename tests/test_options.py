"""Checked against the closed-form Black-Scholes formula written out here, not against QuantLib."""

import datetime as dt
from math import exp, log, sqrt

import pytest
from conftest import DATE
from gs_quant.instrument import EqOption, FXOption
from gs_quant.risk import (
    DollarPrice,
    EqDelta,
    EqGamma,
    EqSpot,
    EqTheta,
    EqVega,
    FXDelta,
    FXGamma,
    FXVega,
    Price,
)
from scipy.stats import norm

EXPIRY = dt.date(2027, 6, 18)
T = (EXPIRY - DATE).days / 365


def bsm(kind, s, k, t, r, q, v):
    d1 = (log(s / k) + (r - q + v * v / 2) * t) / (v * sqrt(t))
    d2 = d1 - v * sqrt(t)
    sign = 1 if kind == "Call" else -1
    return sign * (s * exp(-q * t) * norm.cdf(sign * d1) - k * exp(-r * t) * norm.cdf(sign * d2))


def option(kind="Call", strike=5100, **kwargs):
    return EqOption(
        **{**dict(underlier="SPX", expiration_date=EXPIRY, strike_price=strike, option_type=kind), **kwargs}
    )


@pytest.mark.parametrize("kind", ["Call", "Put"])
@pytest.mark.parametrize("strike", [4000, 5000, 6000])
def test_european_price(local, kind, strike):
    result = option(kind, strike).calc(Price)
    assert result == pytest.approx(bsm(kind, 5000, strike, T, 0.04, 0.015, 0.2), rel=1e-9)
    assert result.unit == {"USD": 1}


def test_quantity_multiplier_and_direction(local):
    one = option().calc(Price)
    assert option(number_of_options=3, multiplier=100).calc(Price) == pytest.approx(300 * one)
    assert option(buy_sell="Sell").calc(Price) == pytest.approx(-one)


def test_equity_greeks_follow_gs_quant_definitions(local):
    def v(s=5000, t=T, vol=0.2):
        return bsm("Call", s, 5100, t, 0.04, 0.015, vol)

    o = option()
    assert o.calc(EqDelta) == pytest.approx((v(5050) - v(4950)) / 2, rel=1e-8)  # per 1% spot move
    assert o.calc(EqGamma) == pytest.approx(v(5050) - 2 * v() + v(4950), rel=1e-6)
    assert o.calc(EqVega) == pytest.approx((v(vol=0.2001) - v(vol=0.1999)) / 2, rel=1e-4)  # per 1bp of vol
    assert o.calc(EqTheta) == pytest.approx(v(t=T - 1 / 365) - v(), rel=1e-6)  # one day
    assert o.calc(EqSpot) == 5000


def test_american_put_is_worth_more_and_american_call_without_dividends_is_not(market):
    import quantkit_local as qk

    flat = market.with_equity("SPX", qk.EquityQuote(5000, 0.2))
    with qk.local_pricing(flat, date=DATE):
        assert option("Put", option_style="American").calc(Price) > option("Put").calc(Price) + 1
        assert option(option_style="American").calc(Price) == pytest.approx(option().calc(Price), rel=1e-3)


def test_american_put_against_published_value():
    """Hull, Options, Futures and Other Derivatives: S=K=50, r=10%, vol=40%, 5 months: 4.278."""
    import quantkit_local as qk

    quotes = qk.MarketData(equities={"X": qk.EquityQuote(50, 0.4)}, curves={"USD": qk.Curve.flat(0.10)})
    expiry = DATE + dt.timedelta(days=152)
    with qk.local_pricing(quotes, date=DATE):
        put = option("Put", 50, underlier="X", expiration_date=expiry, option_style="American")
        assert put.calc(Price) == pytest.approx(4.278, abs=0.01)


def test_non_usd_option_is_local_in_price_and_usd_in_dollar_price_and_risk(local):
    o = option(underlier="SX5E")
    price = o.calc(Price)
    assert price.unit == {"EUR": 1}
    assert o.calc(DollarPrice) == pytest.approx(1.10 * price)
    assert o.calc(EqDelta) == pytest.approx(1.10 * o.calc(EqDelta(currency="local")))
    assert o.calc(Price(currency="USD")) == pytest.approx(1.10 * price)


@pytest.mark.parametrize(("days", "itm", "otm"), [(0, 100, 0), (3, 0, 0)])
def test_expiry(local, days, itm, otm):
    expiry = DATE - dt.timedelta(days=days)
    assert option(strike=4900, expiration_date=expiry).calc(Price) == itm
    assert option(strike=5100, expiration_date=expiry).calc(Price) == otm


def test_resolve_relative_terms(local):
    o = option(strike="ATMF", expiration_date="3m")
    o.resolve()
    assert o.expiration_date == dt.date(2027, 3, 22)
    assert o.strike_price == pytest.approx(5000 * exp(0.025 * 90 / 365))
    assert o.unresolved.strike_price == "ATMF"
    assert option(strike="110%").resolve(in_place=False).strike_price == pytest.approx(5500)
    assert option(strike="ATM").resolve(in_place=False).strike_price == 5000


def test_bumping_spot_does_not_move_an_atm_strike(local):
    assert option(strike="ATM").calc(EqDelta) == pytest.approx(option(strike=5000).calc(EqDelta))


def fx_option(**kwargs):
    terms = dict(
        pair="EURUSD", expiration_date=EXPIRY, strike_price=1.12, option_type="Call", notional_amount=1e6
    )
    return FXOption(**{**terms, **kwargs})


def test_fx_option_price_and_greeks(local):
    def v(s=1.10, vol=0.08):
        return 1e6 * bsm("Call", s, 1.12, T, 0.04, 0.02, vol)

    o = fx_option()
    assert o.calc(Price) == pytest.approx(v(), rel=1e-9)
    assert o.calc(FXDelta) == pytest.approx((v(1.1001) - v(1.0999)) / 0.0002, rel=1e-4)
    assert o.calc(FXGamma) == pytest.approx((v(1.101) - 2 * v() + v(1.099)) / 1e-6, rel=1e-3)
    assert o.calc(FXVega) == pytest.approx((v(vol=0.085) - v(vol=0.075)), rel=1e-3)  # per vol point


def test_fx_option_notional_in_the_other_currency(local):
    expected = fx_option().calc(Price) / 1.12
    assert fx_option(notional_currency="USD").calc(Price) == pytest.approx(expected)


def test_usdjpy_is_priced_in_yen_and_converted(local):
    o = fx_option(pair="USDJPY", strike_price=150)
    price = o.calc(Price)
    assert price.unit == {"JPY": 1}
    assert price == pytest.approx(1e6 * bsm("Call", 150, 150, T, 0.01, 0.04, 0.10), rel=1e-9)
    assert o.calc(DollarPrice) == pytest.approx(price / 150)
