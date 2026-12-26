"""Market data supplied by the user. Nothing in this module fetches data."""

from __future__ import annotations

import datetime as dt
import math
from bisect import bisect_right
from collections.abc import Mapping
from dataclasses import dataclass, field, replace

from .errors import MarketDataError


@dataclass(frozen=True)
class Curve:
    """Continuously compounded Act/365 zero rates, as decimals, keyed by maturity in years.

    Rates are interpolated linearly and held flat beyond the first and last maturities.
    """

    zeros: Mapping[float, float]

    def __post_init__(self) -> None:
        if not self.zeros:
            raise ValueError("a curve needs at least one rate")
        if any(t <= 0 for t in self.zeros):
            raise ValueError("curve maturities must be positive")

    @classmethod
    def flat(cls, rate: float) -> Curve:
        return cls({1.0: rate})

    def shifted(self, amount: float) -> Curve:
        return Curve({t: r + amount for t, r in self.zeros.items()})


@dataclass(frozen=True)
class EquityQuote:
    spot: float
    vol: float
    dividend_yield: float = 0.0
    currency: str = "USD"

    def __post_init__(self) -> None:
        _check_positive(spot=self.spot, vol=self.vol)


@dataclass(frozen=True)
class FxQuote:
    """Units of the second currency of the pair per unit of the first. ``vol`` is only needed for options."""

    spot: float
    vol: float | None = None

    def __post_init__(self) -> None:
        _check_positive(spot=self.spot)
        if self.vol is not None:
            _check_positive(vol=self.vol)


@dataclass(frozen=True)
class MarketData:
    """A snapshot of the market. Rates, vols and yields are decimals: 0.2 is 20%."""

    equities: Mapping[str, EquityQuote] = field(default_factory=dict)
    fx: Mapping[str, FxQuote] = field(default_factory=dict)
    curves: Mapping[str, Curve] = field(default_factory=dict)

    def at(self, date: dt.date) -> MarketData:
        """A single snapshot is used unchanged for every pricing date."""
        return self

    def equity(self, ticker: str) -> EquityQuote:
        return _lookup(self.equities, ticker, "equity quote")

    def fx_quote(self, pair: str) -> FxQuote:
        return _lookup(self.fx, pair, "FX quote")

    def curve(self, currency: str) -> Curve:
        return _lookup(self.curves, currency, "curve")

    def fx_rate(self, base: str, quote: str) -> float:
        """Units of ``quote`` per unit of ``base``, using the direct or the inverse pair."""
        if base == quote:
            return 1.0
        if base + quote in self.fx:
            return self.fx[base + quote].spot
        if quote + base in self.fx:
            return 1.0 / self.fx[quote + base].spot
        raise MarketDataError(f"no FX quote for {base}{quote} or {quote}{base} in the market data")

    def with_equity(self, ticker: str, quote: EquityQuote) -> MarketData:
        return replace(self, equities={**self.equities, ticker: quote})

    def with_fx(self, pair: str, quote: FxQuote) -> MarketData:
        return replace(self, fx={**self.fx, pair: quote})

    def with_curve(self, currency: str, curve: Curve) -> MarketData:
        return replace(self, curves={**self.curves, currency: curve})


class MarketHistory:
    """Snapshots by date, for backtests.

    A date without a snapshot uses the latest earlier one, up to ``max_age_days`` old. Later snapshots are
    never used, so a backtest cannot look ahead.
    """

    def __init__(self, snapshots: Mapping[dt.date, MarketData], max_age_days: int = 5) -> None:
        if not snapshots:
            raise ValueError("a market history needs at least one snapshot")
        self._dates = sorted(snapshots)
        self._snapshots = dict(snapshots)
        self._max_age = dt.timedelta(days=max_age_days)

    def at(self, date: dt.date) -> MarketData:
        position = bisect_right(self._dates, date)
        if position == 0:
            raise MarketDataError(f"no market data on or before {date}")
        latest = self._dates[position - 1]
        if date - latest > self._max_age:
            raise MarketDataError(f"the latest market data for {date} is from {latest}, which is too old")
        return self._snapshots[latest]


def demo_market() -> MarketData:
    """Made-up round numbers for trying the library out. Not real market data."""
    return MarketData(
        equities={
            ".SPX": EquityQuote(spot=5000.0, vol=0.20, dividend_yield=0.015),
            "AAPL UW": EquityQuote(spot=200.0, vol=0.30, dividend_yield=0.005),
        },
        fx={"EURUSD": FxQuote(1.10, 0.08), "GBPUSD": FxQuote(1.30, 0.09), "USDJPY": FxQuote(150.0, 0.10)},
        curves={
            "USD": Curve({1.0: 0.040, 5.0: 0.037, 10.0: 0.039, 30.0: 0.041}),
            "EUR": Curve({1.0: 0.022, 5.0: 0.024, 10.0: 0.027, 30.0: 0.028}),
            "GBP": Curve({1.0: 0.040, 5.0: 0.039, 10.0: 0.042, 30.0: 0.046}),
            "JPY": Curve({1.0: 0.007, 5.0: 0.011, 10.0: 0.015, 30.0: 0.024}),
        },
    )


def _check_positive(**values: float) -> None:
    for name, value in values.items():
        if not (math.isfinite(value) and value > 0):
            raise ValueError(f"{name} must be a positive number, got {value}")


def _lookup(quotes: Mapping, key: str, kind: str) -> object:
    try:
        return quotes[key]
    except KeyError:
        raise MarketDataError(f"no {kind} for {key!r} in the market data") from None
