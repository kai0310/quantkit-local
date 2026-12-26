"""Curves built from par swap rates."""

import datetime as dt
import math
import pickle

import pytest
import QuantLib as ql
from gs_quant.instrument import EqOption, FXOption, IRSwap
from gs_quant.risk import EqTheta, IRDeltaParallel, IRFwdRate, Price
from hypothesis import given, settings
from hypothesis import strategies as st

import quantkit_local as qk
from quantkit_local.pricers import quantlib_state, zero_curve

DATE = dt.date(2026, 12, 22)
QUOTES = {"1w": 0.0415, "6m": 0.04, "1y": 0.039, "18m": 0.038, "2y": 0.037, "10y": 0.039, "30y": 0.041}
CURRENCIES = ["USD", "EUR", "GBP", "JPY"]


def par_market(quotes=QUOTES, **kwargs):
    return qk.MarketData(curves={c: qk.ParCurve(quotes) for c in CURRENCIES}, **kwargs)


def calc(market, instrument, measure, date=DATE):
    with qk.local_pricing(market, date=date):
        return instrument.calc(measure)


def built(currency="USD", quotes=QUOTES, date=DATE):
    with quantlib_state():
        return zero_curve(par_market(quotes), currency, date)


@pytest.mark.parametrize("currency", CURRENCIES)
@pytest.mark.parametrize(
    "date",
    [
        DATE,
        dt.date(2024, 2, 27),  # spot is the last day of February in a leap year
        dt.date(2024, 2, 29),
        dt.date(2025, 2, 26),  # spot is 28 February
        dt.date(2025, 6, 26),  # spot is the last business day of June
        dt.date(2025, 6, 28),  # Saturday
        dt.date(2025, 12, 31),
        dt.date(2025, 4, 28),  # Japanese holidays follow
    ],
)
def test_every_quote_is_the_par_rate_of_a_new_swap(currency, date):
    for tenor, rate in QUOTES.items():
        swap = IRSwap("Pay", tenor, currency, fixed_rate=rate, notional_amount=1e6)
        assert calc(par_market(), swap, IRFwdRate, date) / 100 == pytest.approx(rate, abs=1e-12)
        assert calc(par_market(), swap, Price, date) == pytest.approx(0, abs=1e-5)


@settings(max_examples=30, deadline=None)
@given(st.lists(st.floats(-0.01, 0.08), min_size=4, max_size=4))
def test_quotes_are_repriced_whatever_their_level(rates):
    quotes = dict(zip(("3m", "1y", "3y", "10y"), rates, strict=True))
    for tenor, rate in quotes.items():
        par = calc(par_market(quotes), IRSwap("Pay", tenor, "EUR"), IRFwdRate) / 100
        assert par == pytest.approx(rate, abs=1e-11)


@pytest.mark.parametrize(
    ("currency", "start", "end", "basis"),
    [
        ("USD", dt.date(2026, 12, 24), dt.date(2027, 6, 24), 360),
        ("GBP", dt.date(2026, 12, 22), dt.date(2027, 6, 22), 365),
    ],
)
def test_a_single_quote_matches_the_formula(currency, start, end, basis):
    days = (end - start).days
    expected = math.log(1 + 0.04 * days / basis) * 365 / days
    assert built(currency, {"6m": 0.04}).zero_rate(100) == pytest.approx(expected, abs=1e-13)


def test_delta_of_a_par_swap_is_one_basis_point_of_its_annuity():
    market = par_market()
    price = {
        rate: calc(market, IRSwap("Pay", "10y", "USD", fixed_rate=rate, notional_amount=1e6), Price)
        for rate in (0.039, 0.0391)
    }
    swap = IRSwap("Pay", "10y", "USD", fixed_rate=0.039, notional_amount=1e6)
    delta = calc(market, swap, IRDeltaParallel)
    assert delta == pytest.approx(price[0.039] - price[0.0391], rel=1e-5)

    # The same curve, given as zero rates: a shift of the zero rates is a different move.
    zeros = qk.MarketData(curves={"USD": built()})
    assert calc(zeros, swap, Price) == pytest.approx(0, abs=1e-5)
    assert abs(calc(zeros, swap, IRDeltaParallel) / delta - 1) > 0.01


def test_delta_does_not_move_past_rates():
    swap = IRSwap(
        "Pay", "1y", "USD", effective_date=dt.date(2026, 3, 2), fixed_rate=0.03, notional_amount=1e6
    )
    history = qk.MarketHistory({DATE - dt.timedelta(i): par_market() for i in range(300)})
    by_hand = [
        calc(
            qk.MarketHistory(
                {
                    DATE - dt.timedelta(i): par_market({t: r + (i == 0) * bump for t, r in QUOTES.items()})
                    for i in range(300)
                }
            ),
            swap,
            Price,
        )
        for bump in (1e-4, -1e-4)
    ]
    assert calc(history, swap, IRDeltaParallel) == pytest.approx((by_hand[0] - by_hand[1]) / 2, rel=1e-6)


@pytest.mark.parametrize("currency", CURRENCIES)
def test_a_started_swap_uses_the_curve_of_each_past_day(currency):
    """Only the shortest quote is used for past rates. The result must be that of the whole curve."""
    days = [DATE - dt.timedelta(i) for i in range(120)]
    zeros = qk.MarketHistory({d: qk.MarketData(curves={currency: built(currency, date=d)}) for d in days})
    swap = IRSwap(
        "Pay", "2y", currency, effective_date=dt.date(2026, 9, 15), fixed_rate=0.03, notional_amount=1e6
    )
    assert calc(par_market(), swap, Price) == pytest.approx(calc(zeros, swap, Price), abs=1e-6)


def test_past_fixings_do_not_leak_into_the_curve():
    later = DATE + dt.timedelta(days=2)
    fixings = {d: 0.5 for d in (dt.date(2026, 12, 21), DATE, dt.date(2026, 12, 23))}
    market = par_market({"1m": 0.0301}, fixings={"GBP": qk.Fixings(fixings)})
    started = IRSwap("Pay", "1y", "GBP", effective_date=dt.date(2026, 12, 21), fixed_rate=0.03)
    calc(market, started, Price, later)
    assert calc(market, IRSwap("Pay", "1m", "GBP"), IRFwdRate) == pytest.approx(3.01, abs=1e-10)


def test_options_use_the_built_curve():
    quotes = {
        "equities": {"SPX": qk.EquityQuote(5000.0, 0.2, 0.015)},
        "fx": {"EURUSD": qk.FxQuote(1.1, 0.08)},
    }
    zeros = qk.MarketData(curves={"USD": built("USD"), "EUR": built("EUR")}, **quotes)
    for option in (
        EqOption("SPX", "2y", "ATMF", "Call", "European"),
        FXOption(pair="EURUSD", expiration_date="2y", strike_price="ATMF", option_type="Call"),
    ):
        assert calc(par_market(**quotes), option, Price) == pytest.approx(calc(zeros, option, Price))
    option = EqOption("SPX", "2y", "ATMF", "Call", "European")
    assert calc(par_market(**quotes), option, EqTheta) == pytest.approx(calc(zeros, option, EqTheta))


@pytest.mark.parametrize(
    ("rates", "message"),
    [
        ({}, "at least one"),
        ({"10y": math.nan}, "finite"),
        ({"10y": math.inf}, "finite"),
        ({"ten": 0.04}, "not a swap tenor"),
        ({"0y": 0.04}, "not a swap tenor"),
        ({"-1y": 0.04}, "not a swap tenor"),
        ({"5d": 0.04}, "not a swap tenor"),
        ({"100y": 0.04}, "not a swap tenor"),
        ({1: 0.04}, "not a swap tenor"),
        ({"1y": 0.04, "12m": 0.04}, "same tenor"),
        ({"1y": 0.04, "1Y": 0.04}, "same tenor"),
    ],
)
def test_bad_quotes_are_refused(rates, message):
    with pytest.raises(ValueError, match=message):
        qk.ParCurve(rates)


def test_quotes_that_do_not_make_a_curve_are_errors():
    swap = IRSwap("Pay", "1m", "USD")
    with pytest.raises(qk.MarketDataError, match="same day"):
        calc(par_market({"4w": 0.04, "1m": 0.04}), swap, Price, dt.date(2025, 1, 30))
    with pytest.raises(qk.LocalPricingError, match="no USD curve"):
        calc(par_market({"1y": 0.04, "2y": -3.0}), swap, Price)


def test_a_currency_without_a_swap_convention_is_an_error():
    market = qk.MarketData(
        equities={"NESN": qk.EquityQuote(100.0, 0.2, currency="CHF")},
        curves={"CHF": qk.ParCurve({"1y": 0.01})},
    )
    with pytest.raises(qk.UnsupportedError, match="CHF"):
        calc(market, EqOption("NESN", "1y", 100, "Call", "European"), Price)


def test_quotes_cannot_be_changed_and_can_be_pickled():
    rates = {"10Y": 0.04, " 6m": 0.03}
    curve = qk.ParCurve(rates)
    rates["10Y"] = 0.5
    assert curve.quotes == (("6m", 0.03), ("10y", 0.04))
    with pytest.raises(TypeError):
        curve.rates["10y"] = 0.5
    assert pickle.loads(pickle.dumps(curve)) == curve
    assert curve.shifted(0.01).rates["10y"] == pytest.approx(0.05)


def test_the_longest_tenor_can_be_priced():
    market = par_market({"10y": 0.04, "99y": 0.03})
    assert calc(market, IRSwap("Pay", "99y", "USD"), IRFwdRate) == pytest.approx(3, abs=1e-10)


def test_building_a_curve_keeps_the_evaluation_date():
    evaluation_date = ql.Date(1, 7, 2024)
    with quantlib_state():
        ql.Settings.instance().evaluationDate = evaluation_date
        zero_curve(par_market({"1y": 0.0123}), "USD", DATE)  # built
        assert ql.Settings.instance().evaluationDate == evaluation_date
        with pytest.raises(qk.LocalPricingError):
            zero_curve(par_market({"1y": 0.04, "2y": -3.0}), "USD", DATE)
        assert ql.Settings.instance().evaluationDate == evaluation_date
