"""QuantLib pricing of gs-quant instruments.

Each pricer has two steps. ``resolve`` turns relative terms (``3m``, ``ATMF``) into dates and numbers, and
``price`` values an instrument whose terms are all concrete. Risk is a bump of the market between two calls to
``price``, so a bump never moves the strike.

QuantLib keeps the evaluation date and index fixings in global state. Callers must be inside
``quantlib_state()``, which takes a lock and puts the global state back afterwards.
"""

from __future__ import annotations

import datetime as dt
import math
import re
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from enum import Enum
from functools import lru_cache
from typing import Any, NamedTuple, Protocol

import QuantLib as ql
from gs_quant.common import PayReceive
from gs_quant.instrument import EqOption, FXOption, Instrument, IRSwap

from .errors import LocalPricingError, MarketDataError, UnsupportedError
from .market import Curve, MarketData, ParCurve, to_date

QL_LOCK = threading.RLock()

_DAY_COUNT = ql.Actual365Fixed()
_TENOR = re.compile(r"(\d+)([dbwmy])", re.IGNORECASE)
_PERCENT = re.compile(r"(\d+(?:\.\d+)?)%")
_ALWAYS_ALLOWED = {"asset_class", "type", "type_", "name"}


class View(Protocol):
    """The part of ``MarketView`` that pricers use."""

    def at(self, date: dt.date) -> MarketData: ...

    def fixing(self, currency: str, date: dt.date) -> float | None: ...


@contextmanager
def quantlib_state() -> Iterator[None]:
    """Hold the lock, use known settings, and leave QuantLib's global settings as they were.

    Other code that uses QuantLib on another thread at the same time does not take this lock.
    """
    settings = ql.Settings.instance()
    with QL_LOCK:
        date = settings.evaluationDate
        flags = settings.includeReferenceDateEvents, settings.enforcesTodaysHistoricFixings
        settings.includeReferenceDateEvents = settings.enforcesTodaysHistoricFixings = False
        try:
            yield
        except (RuntimeError, OverflowError) as error:
            raise LocalPricingError(f"QuantLib could not price this: {error}") from error
        finally:
            settings.includeReferenceDateEvents, settings.enforcesTodaysHistoricFixings = flags
            if date == ql.Date.todaysDate():
                # An evaluation date that was never set reads as today. Do not pin it.
                settings.resetEvaluationDate()
            else:
                settings.evaluationDate = date


def text(value: object) -> str:
    return str(value.value if isinstance(value, Enum) else value)


def to_ql(date: dt.date) -> ql.Date:
    return ql.Date(date.day, date.month, date.year)


def to_py(date: ql.Date) -> dt.date:
    return dt.date(date.year(), date.month(), date.dayOfMonth())


def curve_handle(curve: Curve, date: dt.date) -> ql.YieldTermStructureHandle:
    today = to_ql(date)
    nodes = curve.nodes
    first, last = nodes[0][1], nodes[-1][1]
    if len(nodes) == 1:
        return ql.YieldTermStructureHandle(ql.FlatForward(today, first, _DAY_COUNT))
    # QuantLib extrapolates with the last forward rate, not the last zero rate, so end with a node far away.
    dates = [today, *(today + days for days, _ in nodes), ql.Date.maxDate()]
    rates = [first, *(rate for _, rate in nodes), last]
    return ql.YieldTermStructureHandle(ql.ZeroCurve(dates, rates, _DAY_COUNT))


def _add_tenor(start: dt.date, tenor: str, calendar: ql.Calendar, adjust: bool) -> dt.date:
    match = _TENOR.fullmatch(tenor.strip())
    if match is None:
        raise UnsupportedError(f"cannot read {tenor!r} as a date: use a date or a tenor such as 3m or 10y")
    count, unit = int(match.group(1)), match.group(2).lower()
    if unit == "b":
        return to_py(calendar.advance(to_ql(start), count, ql.Days))
    end = to_ql(start) + ql.Period(f"{count}{unit.upper()}")
    return to_py(calendar.adjust(end, ql.Following) if adjust else end)


def _to_date(value: dt.date | str, start: dt.date, calendar: ql.Calendar, adjust: bool = True) -> dt.date:
    if isinstance(value, dt.date):
        return to_date(value)
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        return _add_tenor(start, value, calendar, adjust)


def _number(value: object, name: str) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        number = math.nan
    if not math.isfinite(number):
        raise UnsupportedError(f"{name}={value!r} is not supported: use a number")
    return number


def _positive(value: object, name: str) -> float:
    number = _number(value, name)
    if number <= 0:
        raise UnsupportedError(f"{name} must be positive, got {value}")
    return number


def _strike(value: float | str | None, spot: float, forward: Callable[[], float]) -> float:
    if value is None:
        raise UnsupportedError(
            "strike_price is required: use a number, 'ATM', 'ATMF' or a percentage of spot"
        )
    if isinstance(value, str):
        label = value.strip().upper()
        if label in ("ATM", "ATMS"):
            return spot
        if label == "ATMF":
            return forward()
        percent = _PERCENT.fullmatch(label)
        if percent:
            return spot * _positive(percent.group(1), "strike_price") / 100
    return _positive(value, "strike_price")


def _direction(instrument: Instrument) -> int:
    side = text(instrument.buy_sell or "Buy")
    if side not in ("Buy", "Sell"):
        raise UnsupportedError(f"buy_sell={side!r} is not supported")
    return 1 if side == "Buy" else -1


def _option_type(instrument: Instrument) -> int:
    kind = text(instrument.option_type)
    if kind not in ("Call", "Put"):
        raise UnsupportedError(f"option_type={kind!r} is not supported: use Call or Put")
    return ql.Option.Call if kind == "Call" else ql.Option.Put


def _option_value(
    kind: int,
    strike: float,
    expiry: dt.date,
    american: bool,
    date: dt.date,
    spot: float,
    vol: float,
    discount: Curve,
    carry: Curve,
) -> float:
    """Black-Scholes-Merton value of one option. ``carry`` is the dividend yield or the foreign rate."""
    if date > expiry:
        return 0.0
    if date == expiry:
        return max(spot - strike, 0.0) if kind == ql.Option.Call else max(strike - spot, 0.0)
    today, end = to_ql(date), to_ql(expiry)
    ql.Settings.instance().evaluationDate = today
    process = ql.BlackScholesMertonProcess(
        ql.QuoteHandle(ql.SimpleQuote(spot)),
        curve_handle(carry, date),
        curve_handle(discount, date),
        ql.BlackVolTermStructureHandle(ql.BlackConstantVol(today, ql.NullCalendar(), vol, _DAY_COUNT)),
    )
    exercise = ql.AmericanExercise(today, end) if american else ql.EuropeanExercise(end)
    option = ql.VanillaOption(ql.PlainVanillaPayoff(kind, strike), exercise)
    if not american:
        option.setPricingEngine(ql.AnalyticEuropeanEngine(process))
        return option.NPV()
    option.setPricingEngine(ql.FdBlackScholesVanillaEngine(process, 200, 400))
    # The finite-difference value can fall slightly below what immediate exercise pays.
    return max(option.NPV(), spot - strike if kind == ql.Option.Call else strike - spot)


def _forward(spot: float, discount: Curve, carry: Curve, date: dt.date, expiry: dt.date) -> float:
    end = to_ql(expiry)
    return spot * curve_handle(carry, date).discount(end) / curve_handle(discount, date).discount(end)


class Pricer(ABC):
    fields: set[str]

    def check_fields(self, instrument: Instrument) -> None:
        """Reject terms that would otherwise be silently ignored."""
        for name in type(instrument).properties() - self.fields - _ALWAYS_ALLOWED:
            value = getattr(instrument, name, None)
            if value is not None and value != 0:
                raise UnsupportedError(f"{type(instrument).__name__}.{name}={text(value)!r} is not supported")

    @abstractmethod
    def resolve(self, instrument: Instrument, date: dt.date, market: View) -> dict[str, Any]: ...

    @abstractmethod
    def price(self, instrument: Instrument, date: dt.date, market: View) -> float:
        """Present value in ``currency``."""

    @abstractmethod
    def currency(self, instrument: Instrument, snapshot: MarketData) -> str: ...


class EqOptionPricer(Pricer):
    fields = {
        "underlier",
        "expiration_date",
        "strike_price",
        "option_type",
        "option_style",
        "number_of_options",
        "multiplier",
        "buy_sell",
    }

    def resolve(self, instrument: EqOption, date: dt.date, market: View) -> dict[str, Any]:
        if instrument.expiration_date is None:
            raise UnsupportedError("expiration_date is required")
        style = text(instrument.option_style or "European")
        if style not in ("European", "American"):
            raise UnsupportedError(f"option_style={style!r} is not supported: use European or American")
        _option_type(instrument)
        snapshot = market.at(date)
        quote = snapshot.equity(str(instrument.underlier))
        expiry = _to_date(instrument.expiration_date, date, ql.WeekendsOnly())
        strike = _strike(
            instrument.strike_price,
            quote.spot,
            lambda: _forward(
                quote.spot,
                zero_curve(snapshot, quote.currency, date),
                Curve.flat(quote.dividend_yield),
                date,
                expiry,
            ),
        )
        count, multiplier = instrument.number_of_options, instrument.multiplier
        return {
            "expiration_date": expiry,
            "strike_price": strike,
            "option_style": style,
            "number_of_options": 1.0 if count is None else _number(count, "number_of_options"),
            "multiplier": 1.0 if multiplier is None else _positive(multiplier, "multiplier"),
        }

    def price(self, instrument: EqOption, date: dt.date, market: View) -> float:
        snapshot = market.at(date)
        quote = snapshot.equity(str(instrument.underlier))
        value = _option_value(
            _option_type(instrument),
            instrument.strike_price,
            instrument.expiration_date,
            text(instrument.option_style) == "American",
            date,
            quote.spot,
            quote.vol,
            zero_curve(snapshot, quote.currency, date),
            Curve.flat(quote.dividend_yield),
        )
        size = _direction(instrument) * instrument.number_of_options * instrument.multiplier
        return size * value

    def currency(self, instrument: EqOption, snapshot: MarketData) -> str:
        return snapshot.equity(str(instrument.underlier)).currency


class FXOptionPricer(Pricer):
    fields = {
        "pair",
        "expiration_date",
        "strike_price",
        "option_type",
        "notional_amount",
        "notional_currency",
        "buy_sell",
    }

    def resolve(self, instrument: FXOption, date: dt.date, market: View) -> dict[str, Any]:
        if instrument.expiration_date is None:
            raise UnsupportedError("expiration_date is required")
        _option_type(instrument)
        pair = fx_pair(instrument)
        base, quote_currency = pair[:3], pair[3:]
        currency = text(instrument.notional_currency or base)
        if currency not in (base, quote_currency):
            raise UnsupportedError(f"notional_currency={currency!r} is not in {pair}")
        snapshot = market.at(date)
        spot = snapshot.fx_quote(pair).spot
        expiry = _to_date(instrument.expiration_date, date, ql.WeekendsOnly())
        strike = _strike(
            instrument.strike_price,
            spot,
            lambda: _forward(
                spot,
                zero_curve(snapshot, quote_currency, date),
                zero_curve(snapshot, base, date),
                date,
                expiry,
            ),
        )
        amount = instrument.notional_amount
        return {
            "expiration_date": expiry,
            "strike_price": strike,
            "notional_currency": currency,
            "notional_amount": 1.0 if amount is None else _number(amount, "notional_amount"),
        }

    def price(self, instrument: FXOption, date: dt.date, market: View) -> float:
        pair = fx_pair(instrument)
        base, quote_currency = pair[:3], pair[3:]
        snapshot = market.at(date)
        quote = snapshot.fx_quote(pair)
        if quote.vol is None:
            raise MarketDataError(f"the FX quote for {pair} has no vol")
        value = _option_value(
            _option_type(instrument),
            instrument.strike_price,
            instrument.expiration_date,
            False,
            date,
            quote.spot,
            quote.vol,
            zero_curve(snapshot, quote_currency, date),
            zero_curve(snapshot, base, date),
        )
        amount = instrument.notional_amount
        if text(instrument.notional_currency) == quote_currency:
            amount /= instrument.strike_price
        return _direction(instrument) * amount * value

    def currency(self, instrument: FXOption, snapshot: MarketData) -> str:
        return fx_pair(instrument)[3:]


def fx_pair(instrument: FXOption) -> str:
    pair = str(instrument.pair or "").replace("/", "").replace(" ", "").upper()
    if not (len(pair) == 6 and pair.isalpha() and pair[:3] != pair[3:]):
        raise UnsupportedError(f"pair={instrument.pair!r} is not supported: use a pair such as EURUSD")
    return pair


class SwapConvention(NamedTuple):
    standard_index: Callable[[], ql.OvernightIndex]
    settlement_days: int
    payment_lag: int
    day_count: ql.DayCounter

    def private_index(
        self, curve: ql.YieldTermStructureHandle, prefix: str = "quantkit-local"
    ) -> ql.OvernightIndex:
        """The standard index under a private name.

        QuantLib stores fixings by index name for the whole process. This keeps ours away from the user's.
        """
        index = self.standard_index()
        return ql.OvernightIndex(
            f"{prefix} {index.familyName()}",
            index.fixingDays(),
            index.currency(),
            index.fixingCalendar(),
            index.dayCounter(),
            curve,
        )

    def spot_date(self, date: dt.date) -> dt.date:
        """The start of a new swap traded on ``date``."""
        calendar = self.standard_index().fixingCalendar()
        return to_py(calendar.advance(calendar.adjust(to_ql(date)), self.settlement_days, ql.Days))

    def swap(
        self,
        index: ql.OvernightIndex,
        curve: ql.YieldTermStructureHandle,
        effective: dt.date,
        termination: dt.date,
        rate: float = 0.0,
        notional: float = 1.0,
        side: int = ql.Swap.Payer,
        telescopic: bool = False,
    ) -> ql.OvernightIndexedSwap:
        return ql.MakeOIS(
            ql.Period(),
            index,
            rate,
            effectiveDate=to_ql(effective),
            terminationDate=to_ql(termination),
            nominal=notional,
            swapType=side,
            paymentLag=self.payment_lag,
            fixedLegDayCount=self.day_count,
            discountingTermStructure=curve,
            telescopicValueDates=telescopic,
        )


_TONA = getattr(ql, "Tonar", None) or ql.Tona  # renamed in newer QuantLib releases

SWAP_CONVENTIONS = {
    "USD": SwapConvention(ql.Sofr, 2, 2, ql.Actual360()),
    "EUR": SwapConvention(ql.Estr, 2, 1, ql.Actual360()),
    "GBP": SwapConvention(ql.Sonia, 0, 0, ql.Actual365Fixed()),
    "JPY": SwapConvention(_TONA, 2, 2, ql.Actual365Fixed()),
}


def zero_curve(snapshot: MarketData, currency: str, date: dt.date) -> Curve:
    """The zero curve of ``currency``, built for ``date`` if the market data has par rates."""
    curve = snapshot.curve(currency)
    return _bootstrap(curve.quotes, currency, date) if isinstance(curve, ParCurve) else curve


def _overnight_growth(snapshot: MarketData, currency: str, date: dt.date, days: int) -> float:
    """Growth of 1 over the first few days of the curve."""
    curve = snapshot.curve(currency)
    if isinstance(curve, ParCurve):
        # Zero rates are flat before the first maturity, so only the shortest quote matters here. A swap that
        # started long ago needs this for every business day since.
        curve = _bootstrap(curve.quotes[:1], currency, date)
    return math.exp(curve.zero_rate(days) * days / 365)


@lru_cache(maxsize=4096)
def _bootstrap(quotes: tuple[tuple[str, float], ...], currency: str, date: dt.date) -> Curve:
    """Zero rates at which a new swap of each tenor, as ``IRSwapPricer`` prices it, has the quoted par rate.

    There is one zero rate for each quote, on the last payment date of its swap. QuantLib's OISRateHelper is
    not used: around weekends and month ends its dates differ from those of the priced swap, which moved the
    par rate by up to 1bp.
    """
    convention = SWAP_CONVENTIONS.get(currency)
    if convention is None:
        raise UnsupportedError(
            f"a ParCurve for {currency} is not supported: use {', '.join(SWAP_CONVENTIONS)}, or a Curve"
        )
    settings = ql.Settings.instance()
    evaluation_date = settings.evaluationDate
    settings.evaluationDate = to_ql(date)
    try:
        handle = ql.RelinkableYieldTermStructureHandle()
        # Another name than the index of priced swaps, whose past fixings must not leak into the curve
        index = convention.private_index(handle, "quantkit-local curve")
        effective = convention.spot_date(date)
        zeros: dict[float, float] = {}
        last_day = 0
        for tenor, quote in quotes:
            termination = _add_tenor(effective, tenor, index.fixingCalendar(), adjust=False)
            swap = convention.swap(index, handle, effective, termination, telescopic=True)
            day = max(flow.date() for flow in swap.overnightLeg()) - to_ql(date)
            if day <= last_day:
                raise MarketDataError(f"the {currency} rate for {tenor} ends on the same day as another one")
            last_day = day

            def error(zero: float) -> float:
                curve = Curve({**zeros, day / 365: zero})  # noqa: B023
                handle.linkTo(curve_handle(curve, date).currentLink())
                return swap.fairRate() - quote  # noqa: B023

            zeros[day / 365] = ql.Brent().solve(error, 1e-14, quote, 1e-3)
        return Curve(zeros)
    except RuntimeError as failure:
        raise LocalPricingError(f"no {currency} curve on {date} fits the par rates: {failure}") from failure
    finally:
        settings.evaluationDate = evaluation_date


class IRSwapPricer(Pricer):
    """Fixed against compounded overnight rate, valued on one curve per currency."""

    fields = {
        "pay_or_receive",
        "termination_date",
        "effective_date",
        "notional_currency",
        "notional_amount",
        "fixed_rate",
    }

    def resolve(self, instrument: IRSwap, date: dt.date, market: View) -> dict[str, Any]:
        _swap_type(instrument)
        if instrument.termination_date is None:
            raise UnsupportedError("termination_date is required")
        convention = _swap_convention(instrument)
        calendar = convention.standard_index().fixingCalendar()
        if instrument.effective_date is None:
            effective = convention.spot_date(date)
        else:
            effective = _to_date(instrument.effective_date, date, calendar)
        # Left unadjusted: QuantLib moves each coupon date itself. Moving the end date first would add a
        # coupon period of a day or two whenever the end falls on a holiday.
        termination = _to_date(instrument.termination_date, effective, calendar, adjust=False)
        if termination <= effective:
            raise UnsupportedError(f"termination_date {termination} is not after effective_date {effective}")
        amount = instrument.notional_amount
        values = {
            "effective_date": effective,
            "termination_date": termination,
            "notional_amount": 1.0 if amount is None else _number(amount, "notional_amount"),
        }
        rate = instrument.fixed_rate
        if rate is None or (isinstance(rate, str) and rate.strip().upper() == "ATM"):
            values["fixed_rate"] = self.par_rate(instrument.clone(**values, fixed_rate=0.0), date, market)
        else:
            values["fixed_rate"] = _number(rate, "fixed_rate")
        return values

    def price(self, instrument: IRSwap, date: dt.date, market: View) -> float:
        if date >= instrument.termination_date + dt.timedelta(days=10):
            return 0.0
        return self._swap(instrument, date, market, instrument.notional_amount).NPV()

    def currency(self, instrument: IRSwap, snapshot: MarketData) -> str:
        return text(instrument.notional_currency)

    def par_rate(self, instrument: IRSwap, date: dt.date, market: View) -> float:
        return self._swap(instrument, date, market, notional=1.0).fairRate()

    def _swap(
        self, instrument: IRSwap, date: dt.date, market: View, notional: float
    ) -> ql.OvernightIndexedSwap:
        convention = _swap_convention(instrument)
        currency = text(instrument.notional_currency)
        ql.Settings.instance().evaluationDate = to_ql(date)
        discount = curve_handle(zero_curve(market.at(date), currency, date), date)
        index = convention.private_index(discount)
        self._set_fixings(index, instrument, date, market, currency)
        return convention.swap(
            index,
            discount,
            instrument.effective_date,
            instrument.termination_date,
            instrument.fixed_rate,
            notional,
            _swap_type(instrument),
        )

    @staticmethod
    def _set_fixings(
        index: ql.OvernightIndex, instrument: IRSwap, date: dt.date, market: View, currency: str
    ) -> None:
        """Past overnight rates that were not supplied are implied by the curve of the day."""
        index.clearFixings()
        calendar = index.fixingCalendar()
        day = calendar.adjust(to_ql(instrument.effective_date), ql.Preceding)
        last = min(to_ql(date), to_ql(instrument.termination_date))
        while day < last:
            past = to_py(day)
            following = calendar.advance(day, 1, ql.Days)
            fixing = market.fixing(currency, past)
            if fixing is None:
                days = following - day
                growth = _overnight_growth(market.at(past), currency, past, days)
                fixing = (growth - 1) / index.dayCounter().yearFraction(day, following)
            index.addFixing(day, fixing, True)
            day = following


def _swap_type(instrument: IRSwap) -> int:
    side = instrument.pay_or_receive
    if side == PayReceive.Pay:
        return ql.Swap.Payer
    if side == PayReceive.Receive:
        return ql.Swap.Receiver
    raise UnsupportedError(f"pay_or_receive={text(side)!r} is not supported: use Pay or Receive")


def _swap_convention(instrument: IRSwap) -> SwapConvention:
    currency = text(instrument.notional_currency)
    if currency not in SWAP_CONVENTIONS:
        supported = ", ".join(SWAP_CONVENTIONS)
        raise UnsupportedError(f"notional_currency={currency!r} is not supported for swaps: use {supported}")
    return SWAP_CONVENTIONS[currency]


PRICERS: dict[type[Instrument], Pricer] = {
    EqOption: EqOptionPricer(),
    FXOption: FXOptionPricer(),
    IRSwap: IRSwapPricer(),
}


def pricer_for(instrument: Instrument) -> Pricer:
    pricer = PRICERS.get(type(instrument))
    if pricer is None:
        supported = ", ".join(c.__name__ for c in PRICERS)
        raise UnsupportedError(f"{type(instrument).__name__} is not supported: use {supported}")
    pricer.check_fields(instrument)
    return pricer
