"""Market data supplied by the user. Nothing in this module fetches data."""

from __future__ import annotations

import datetime as dt
import math
import re
from bisect import bisect_right
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from functools import cached_property
from typing import Any, NoReturn, Protocol, TypeVar

from .errors import MarketDataError

K = TypeVar("K")
V = TypeVar("V")

_MAX_MATURITY = 100  # years; QuantLib dates end in 2199
_SWAP_TENOR = re.compile(r"([1-9]\d*)([wmy])")
_MONTHS = {"w": 12 * 7 / 365.25, "m": 1, "y": 12}


class FrozenDict(dict[K, V]):
    """A dict that cannot be changed, so that a snapshot cannot change after it has been priced or cached."""

    def _refuse(self, *args: object, **kwargs: object) -> NoReturn:
        raise TypeError("market data cannot be changed: build a new snapshot, for example with with_equity()")

    __setitem__ = __delitem__ = __ior__ = _refuse
    clear = pop = popitem = setdefault = update = _refuse

    def __reduce__(self) -> tuple[Any, ...]:
        return FrozenDict, (dict(self),)


def to_date(value: dt.date) -> dt.date:
    """Drop the time of day. ``datetime`` and pandas ``Timestamp`` do not compare with plain dates."""
    return value.date() if isinstance(value, dt.datetime) else value


class Market(Protocol):
    """Anything that can supply the market data known at the close of a date."""

    def at(self, date: dt.date) -> MarketData: ...


@dataclass(frozen=True)
class Curve:
    """Continuously compounded Act/365 zero rates, as decimals, keyed by maturity in years.

    Zero rates are interpolated linearly in time and held flat before the first and after the last maturity.
    Maturities are rounded to whole days. The forward rate jumps at each maturity, including the last one.
    """

    zeros: Mapping[float, float]

    def __post_init__(self) -> None:
        if not self.zeros:
            raise ValueError("a curve needs at least one rate")
        for years, rate in self.zeros.items():
            if not 0 < years <= _MAX_MATURITY:
                raise ValueError(
                    f"curve maturities must be positive and at most {_MAX_MATURITY}, got {years}"
                )
            _check_finite(rate=rate)
        object.__setattr__(self, "zeros", FrozenDict(self.zeros))
        if len(dict(self.nodes)) != len(self.zeros):
            raise ValueError("two curve maturities fall on the same day")

    @cached_property
    def nodes(self) -> list[tuple[int, float]]:
        """Maturities in days, in order, with their zero rates."""
        return sorted((max(1, round(years * 365)), rate) for years, rate in self.zeros.items())

    def zero_rate(self, days: int) -> float:
        nodes = self.nodes
        position = bisect_right(nodes, days, key=lambda node: node[0])
        if position == 0:
            return nodes[0][1]
        if position == len(nodes):
            return nodes[-1][1]
        (d0, r0), (d1, r1) = nodes[position - 1], nodes[position]
        return r0 + (r1 - r0) * (days - d0) / (d1 - d0)

    @classmethod
    def flat(cls, rate: float) -> Curve:
        return cls({1.0: rate})

    def shifted(self, amount: float) -> Curve:
        return Curve({t: r + amount for t, r in self.zeros.items()})


@dataclass(frozen=True)
class ParCurve:
    """Par rates of overnight index swaps, as decimals, keyed by tenor: ``{"6m": 0.041, "10y": 0.039}``.

    The zero curve is built when something is priced, for the pricing date, so that a new swap of each tenor
    is worth zero at its rate. For USD, EUR, GBP and JPY.
    """

    rates: Mapping[str, float]

    def __post_init__(self) -> None:
        if not self.rates:
            raise ValueError("a curve needs at least one rate")
        rates: dict[str, float] = {}
        lengths = set()
        for key, rate in self.rates.items():
            tenor = str(key).strip().lower()
            length = _months(tenor)
            if length in lengths:
                raise ValueError(f"two rates have the same tenor as {key!r}")
            _check_finite(rate=rate)
            lengths.add(length)
            rates[tenor] = rate
        object.__setattr__(self, "rates", FrozenDict(rates))

    @cached_property
    def quotes(self) -> tuple[tuple[str, float], ...]:
        """Tenors with their rates, shortest first."""
        return tuple(sorted(self.rates.items(), key=lambda quote: _months(quote[0])))

    def shifted(self, amount: float) -> ParCurve:
        return ParCurve({tenor: rate + amount for tenor, rate in self.rates.items()})


@dataclass(frozen=True)
class EquityQuote:
    spot: float
    vol: float
    dividend_yield: float = 0.0
    currency: str = "USD"

    def __post_init__(self) -> None:
        _check_positive(spot=self.spot, vol=self.vol)
        _check_finite(dividend_yield=self.dividend_yield)
        _check_currency(self.currency)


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
class Fixings:
    """Published overnight rates, as decimals, by the date they apply to."""

    rates: Mapping[dt.date, float]

    def __post_init__(self) -> None:
        for rate in self.rates.values():
            _check_finite(rate=rate)
        object.__setattr__(self, "rates", FrozenDict(_by_date(self.rates)))


@dataclass(frozen=True)
class MarketData:
    """A snapshot of the market. Rates, vols and yields are decimals: 0.2 is 20%.

    Without ``as_of`` the snapshot is used for whatever date is priced. With it, pricing with a market dated
    before ``as_of`` is an error. ``fixings`` holds past overnight rates by currency, for swaps that have
    already started.
    """

    equities: Mapping[str, EquityQuote] = field(default_factory=dict)
    fx: Mapping[str, FxQuote] = field(default_factory=dict)
    curves: Mapping[str, Curve | ParCurve] = field(default_factory=dict)
    fixings: Mapping[str, Fixings] = field(default_factory=dict)
    as_of: dt.date | None = None

    def __post_init__(self) -> None:
        for name in ("equities", "fx", "curves", "fixings"):
            object.__setattr__(self, name, FrozenDict(getattr(self, name)))
        for currency in (*self.curves, *self.fixings):
            _check_currency(currency)
        for pair in self.fx:
            if len(pair) != 6 or pair[:3] == pair[3:]:
                raise ValueError(f"{pair!r} is not a currency pair: use a pair such as EURUSD")
            _check_currency(pair[:3])
            _check_currency(pair[3:])
            if pair[3:] + pair[:3] in self.fx:
                raise ValueError(f"{pair} is quoted both ways round: keep one of the two")
        if self.as_of is not None:
            object.__setattr__(self, "as_of", to_date(self.as_of))

    def at(self, date: dt.date) -> MarketData:
        """The snapshot itself, whatever the date, unless it is known to be from later."""
        if self.as_of is not None and self.as_of > date:
            raise MarketDataError(f"the market data is from {self.as_of}, after {date}")
        return self

    def equity(self, ticker: str) -> EquityQuote:
        return _lookup(self.equities, ticker, "equity quote")

    def fx_quote(self, pair: str) -> FxQuote:
        return _lookup(self.fx, pair, "FX quote")

    def curve(self, currency: str) -> Curve | ParCurve:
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

    def with_curve(self, currency: str, curve: Curve | ParCurve) -> MarketData:
        return replace(self, curves={**self.curves, currency: curve})


class MarketHistory:
    """Snapshots by date, for backtests.

    A date without a snapshot uses the latest earlier one, up to ``max_age_days`` old. Later snapshots are
    never used, so a backtest cannot look ahead. Weekends and holidays need no snapshot of their own.
    """

    def __init__(self, snapshots: Mapping[dt.date, MarketData], max_age_days: int = 5) -> None:
        if not snapshots:
            raise ValueError("a market history needs at least one snapshot")
        if max_age_days < 0:
            raise ValueError(f"max_age_days cannot be negative, got {max_age_days}")
        self._snapshots = _by_date(snapshots)
        for date, snapshot in self._snapshots.items():
            if snapshot.as_of is not None and snapshot.as_of > date:
                raise ValueError(f"the snapshot for {date} is from {snapshot.as_of}")
        self._dates = sorted(self._snapshots)
        self._max_age = dt.timedelta(days=max_age_days)

    def at(self, date: dt.date) -> MarketData:
        position = bisect_right(self._dates, date)
        if position == 0:
            raise MarketDataError(f"no market data on or before {date}")
        latest = self._dates[position - 1]
        if date - latest > self._max_age:
            raise MarketDataError(f"the latest market data for {date} is from {latest}, which is too old")
        return self._snapshots[latest]


class MarketView:
    """What was known at the close of ``as_of``. Every calculation reads market data through one of these."""

    def __init__(self, market: Market, as_of: dt.date) -> None:
        self._market, self._as_of = market, as_of

    def at(self, date: dt.date) -> MarketData:
        return self._market.at(min(date, self._as_of))

    def fixing(self, currency: str, date: dt.date) -> float | None:
        """The published overnight rate for ``date``, or None if it has to be implied from the curve.

        An overnight rate is published the next day, so the one for ``as_of`` itself is not known yet.
        """
        fixings = self.at(self._as_of).fixings.get(currency)
        if fixings is None or date >= self._as_of:
            return None
        if date not in fixings.rates:
            raise MarketDataError(f"no {currency} fixing for {date} in the market data")
        return fixings.rates[date]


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


def _months(tenor: str) -> float:
    match = _SWAP_TENOR.fullmatch(tenor)
    months = int(match.group(1)) * _MONTHS[match.group(2)] if match else 0
    if not 0 < months < 12 * _MAX_MATURITY:
        raise ValueError(
            f"{tenor!r} is not a swap tenor: use weeks, months or years such as 6m or 10y, "
            f"less than {_MAX_MATURITY}y"
        )
    return months


def _check_positive(**values: float) -> None:
    for name, value in values.items():
        if not (math.isfinite(value) and value > 0):
            raise ValueError(f"{name} must be a positive number, got {value}")


def _check_finite(**values: float) -> None:
    for name, value in values.items():
        if not math.isfinite(value):
            raise ValueError(f"{name} must be a finite number, got {value}")


def _check_currency(code: str) -> None:
    if not (len(code) == 3 and code.isascii() and code.isalpha() and code.isupper()):
        raise ValueError(f"{code!r} is not a currency code: use a code such as USD")


def _by_date(values: Mapping[dt.date, V]) -> dict[dt.date, V]:
    result = {to_date(date): value for date, value in values.items()}
    if len(result) != len(values):
        raise ValueError("two entries fall on the same date")
    return result


def _lookup(quotes: Mapping[str, V], key: str, kind: str) -> V:
    try:
        return quotes[key]
    except KeyError:
        raise MarketDataError(f"no {kind} for {key!r} in the market data") from None
