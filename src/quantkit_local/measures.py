"""Risk measures, following the definitions in the gs-quant docstrings."""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Callable
from dataclasses import replace
from typing import NamedTuple

from gs_quant.instrument import EqOption, FXOption, Instrument, IRSwap
from gs_quant.risk import RiskMeasure

from .errors import LocalPricingError, UnsupportedError
from .market import MarketData
from .pricers import IRSwapPricer, Pricer, View, fx_pair, text, zero_curve

_BP = 1e-4


class Bumped:
    """A market in which one date's snapshot is replaced and all other dates are untouched."""

    def __init__(self, market: View, date: dt.date, change: Callable[[MarketData], MarketData]) -> None:
        self._market, self._date, self._change = market, date, change

    def at(self, date: dt.date) -> MarketData:
        snapshot = self._market.at(date)
        return self._change(snapshot) if date == self._date else snapshot

    def fixing(self, currency: str, date: dt.date) -> float | None:
        return self._market.fixing(currency, date)


class Calculation(NamedTuple):
    pricer: Pricer
    instrument: Instrument  # resolved
    date: dt.date
    market: View
    currency: str | None  # None is the instrument's own currency

    def value(self, change: Callable[[MarketData], MarketData] | None = None) -> float:
        market = self.market if change is None else Bumped(self.market, self.date, change)
        amount = self.pricer.price(self.instrument, self.date, market)
        if self.currency is None:
            return amount
        snapshot = market.at(self.date)
        return amount * snapshot.fx_rate(self.pricer.currency(self.instrument, snapshot), self.currency)

    @property
    def result_currency(self) -> str:
        return self.currency or self.pricer.currency(self.instrument, self.market.at(self.date))


def _equity(calc: Calculation, spot: float = 1.0, vol: float = 0.0) -> Callable[[MarketData], MarketData]:
    ticker = str(calc.instrument.underlier)

    def change(market: MarketData) -> MarketData:
        quote = market.equity(ticker)
        return market.with_equity(ticker, replace(quote, spot=quote.spot * spot, vol=quote.vol + vol))

    return change


def _fx(calc: Calculation, spot: float = 0.0, vol: float = 0.0) -> Callable[[MarketData], MarketData]:
    pair = fx_pair(calc.instrument)

    def change(market: MarketData) -> MarketData:
        quote = market.fx_quote(pair)
        bumped = None if quote.vol is None else quote.vol + vol
        return market.with_fx(pair, replace(quote, spot=quote.spot + spot, vol=bumped))

    return change


def _eq_delta(c: Calculation) -> float:
    return (c.value(_equity(c, spot=1.01)) - c.value(_equity(c, spot=0.99))) / 2


def _eq_gamma(c: Calculation) -> float:
    return c.value(_equity(c, spot=1.01)) - 2 * c.value() + c.value(_equity(c, spot=0.99))


def _eq_vega(c: Calculation) -> float:
    vol = c.market.at(c.date).equity(str(c.instrument.underlier)).vol
    # A tiny bump is best for the closed formula but too small for the grid used for American options.
    h = min(10 * _BP, vol / 2) if text(c.instrument.option_style) == "American" else 1e-3 * vol
    return (c.value(_equity(c, vol=h)) - c.value(_equity(c, vol=-h))) / (2 * h) * _BP


def _eq_theta(c: Calculation) -> float:
    if c.date >= c.instrument.expiration_date:
        return 0.0  # the payoff is paid, not lost
    # c.market does not go past today, so tomorrow is priced with today's market. Building a curve from the
    # same par rates a day later would move the zero rates, so keep today's.
    snapshot = c.market.at(c.date)
    currency = c.pricer.currency(c.instrument, snapshot)
    zeros = zero_curve(snapshot, currency, c.date)
    tomorrow = c._replace(date=c.date + dt.timedelta(days=1))
    return tomorrow.value(lambda market: market.with_curve(currency, zeros)) - c.value()


def _fx_bump(c: Calculation) -> float:
    """Small compared with the likely move before expiry, or gamma is smeared out just before expiry."""
    quote = c.market.at(c.date).fx_quote(fx_pair(c.instrument))
    years = max(1, (c.instrument.expiration_date - c.date).days) / 365
    return quote.spot * min(1e-3, 0.01 * (quote.vol or 1) * math.sqrt(years))


def _fx_delta(c: Calculation) -> float:
    h = _fx_bump(c)
    return (c.value(_fx(c, spot=h)) - c.value(_fx(c, spot=-h))) / (2 * h)


def _fx_gamma(c: Calculation) -> float:
    h = _fx_bump(c)
    return (c.value(_fx(c, spot=h)) - 2 * c.value() + c.value(_fx(c, spot=-h))) / h**2


def _fx_vega(c: Calculation) -> float:
    h = 1e-3 * (c.market.at(c.date).fx_quote(fx_pair(c.instrument)).vol or 1)
    return (c.value(_fx(c, vol=h)) - c.value(_fx(c, vol=-h))) / (2 * h) * 0.01


def _ir_delta_parallel(c: Calculation) -> float:
    currency = text(c.instrument.notional_currency)

    def shift(amount: float) -> Callable[[MarketData], MarketData]:
        return lambda market: market.with_curve(currency, market.curve(currency).shifted(amount))

    return (c.value(shift(_BP)) - c.value(shift(-_BP))) / 2


def _par_rate_percent(c: Calculation) -> float:
    assert isinstance(c.pricer, IRSwapPricer)
    return 100 * c.pricer.par_rate(c.instrument, c.date, c.market)


class Measure(NamedTuple):
    function: Callable[[Calculation], float]
    instrument: type[Instrument]
    currency: str | None = "USD"
    has_currency: bool = True


MEASURES = {
    "Price": Measure(Calculation.value, Instrument, currency=None),
    "DollarPrice": Measure(Calculation.value, Instrument),
    "EqDelta": Measure(_eq_delta, EqOption),
    "EqGamma": Measure(_eq_gamma, EqOption),
    "EqVega": Measure(_eq_vega, EqOption),
    "EqTheta": Measure(_eq_theta, EqOption),
    "EqSpot": Measure(
        lambda c: c.market.at(c.date).equity(str(c.instrument.underlier)).spot, EqOption, has_currency=False
    ),
    "FXDelta": Measure(_fx_delta, FXOption),
    "FXGamma": Measure(_fx_gamma, FXOption),
    "FXVega": Measure(_fx_vega, FXOption),
    "FXSpot": Measure(
        lambda c: c.market.at(c.date).fx_quote(fx_pair(c.instrument)).spot, FXOption, has_currency=False
    ),
    "IRDeltaParallel": Measure(_ir_delta_parallel, IRSwap),
    "IRFwdRate": Measure(_par_rate_percent, IRSwap, has_currency=False),
}


def calculate(
    risk_measure: RiskMeasure, pricer: Pricer, instrument: Instrument, date: dt.date, market: View
) -> tuple[float, str | None]:
    """Value of a measure for a resolved instrument, with its currency if it has one."""
    parameters = dict(risk_measure.parameters.as_dict()) if getattr(risk_measure, "parameters", None) else {}
    parameters.pop("parameter_type", None)
    name = str(risk_measure.name)
    if name.startswith("IRDelta") and text(parameters.get("aggregation_level")) == "Asset":
        name = "IRDeltaParallel"
        parameters.pop("aggregation_level")

    measure = MEASURES.get(name)
    if measure is None:
        raise UnsupportedError(f"risk measure {risk_measure!r} is not supported: use {', '.join(MEASURES)}")
    if not isinstance(instrument, measure.instrument):
        raise UnsupportedError(f"{name} does not apply to {type(instrument).__name__}")

    currency = measure.currency
    # gs-quant passes currency=... as "value" for some measures and as "currency" for others
    requested = parameters.pop("currency", None) or parameters.pop("value", None)
    if parameters or (requested is not None and not measure.has_currency):
        raise UnsupportedError(f"the parameters of {risk_measure!r} are not supported")
    if requested is not None:
        currency = None if text(requested).lower() == "local" else text(requested).upper()

    calculation = Calculation(pricer, instrument, date, market, currency)
    result = measure.function(calculation)
    if not math.isfinite(result):
        raise LocalPricingError(
            f"{name} of {type(instrument).__name__} is {result}: the inputs are too extreme"
        )
    return result, calculation.result_currency if measure.has_currency else None
