"""QuantLib pricing of gs-quant instruments.

Each pricer has two steps. ``resolve`` turns relative terms (``3m``, ``ATMF``) into dates and numbers, and
``price`` values an instrument whose terms are all concrete. Risk is a bump of the market between two calls to
``price``, so a bump never moves the strike.

QuantLib keeps the evaluation date and index fixings in global state. Callers must hold ``QL_LOCK``.
"""

from __future__ import annotations

import datetime as dt
import re
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable
from enum import Enum
from typing import Any, NamedTuple, Protocol

import QuantLib as ql
from gs_quant.common import PayReceive
from gs_quant.instrument import EqOption, FXOption, Instrument, IRSwap

from .errors import MarketDataError, UnsupportedError
from .market import Curve, MarketData

QL_LOCK = threading.RLock()

_DAY_COUNT = ql.Actual365Fixed()
_TENOR = re.compile(r"(\d+)([dbwmy])", re.IGNORECASE)
_PERCENT = re.compile(r"(\d+(?:\.\d+)?)%")
_ALWAYS_ALLOWED = {"asset_class", "type", "type_", "name"}


class Market(Protocol):
    def at(self, date: dt.date) -> MarketData: ...


class Money(NamedTuple):
    amount: float
    currency: str


def text(value: object) -> str:
    return str(value.value if isinstance(value, Enum) else value)


def to_ql(date: dt.date) -> ql.Date:
    return ql.Date(date.day, date.month, date.year)


def to_py(date: ql.Date) -> dt.date:
    return dt.date(date.year(), date.month(), date.dayOfMonth())


def curve_handle(curve: Curve, date: dt.date) -> ql.YieldTermStructureHandle:
    today = to_ql(date)
    zeros = sorted(curve.zeros.items())
    if len(zeros) == 1:
        return ql.YieldTermStructureHandle(ql.FlatForward(today, zeros[0][1], _DAY_COUNT))
    by_date = {today: zeros[0][1]}
    by_date.update({today + max(1, round(years * 365)): rate for years, rate in zeros})
    structure = ql.ZeroCurve(list(by_date), list(by_date.values()), _DAY_COUNT)
    structure.enableExtrapolation()
    return ql.YieldTermStructureHandle(structure)


def _add_tenor(start: dt.date, tenor: str, calendar: ql.Calendar) -> dt.date:
    match = _TENOR.fullmatch(tenor.strip())
    if match is None:
        raise UnsupportedError(f"cannot read {tenor!r} as a date: use a date or a tenor such as 3m or 10y")
    count, unit = int(match.group(1)), match.group(2).lower()
    if unit == "b":
        return to_py(calendar.advance(to_ql(start), count, ql.Days))
    return to_py(calendar.adjust(to_ql(start) + ql.Period(f"{count}{unit.upper()}"), ql.Following))


def _to_date(value: dt.date | str, start: dt.date, calendar: ql.Calendar) -> dt.date:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        return _add_tenor(start, value, calendar)


def _number(value: object, name: str) -> float:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise UnsupportedError(f"{name}={value!r} is not supported: use a number") from None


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
            return spot * float(percent.group(1)) / 100
    strike = _number(value, "strike_price")
    if strike <= 0:
        raise UnsupportedError(f"strike_price must be positive, got {strike}")
    return strike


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
    option.setPricingEngine(
        ql.FdBlackScholesVanillaEngine(process, 200, 400) if american else ql.AnalyticEuropeanEngine(process)
    )
    return option.NPV()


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
    def resolve(self, instrument: Instrument, date: dt.date, market: Market) -> dict[str, Any]: ...

    @abstractmethod
    def price(self, instrument: Instrument, date: dt.date, market: Market) -> Money: ...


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

    def resolve(self, instrument: EqOption, date: dt.date, market: Market) -> dict[str, Any]:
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
                quote.spot, snapshot.curve(quote.currency), Curve.flat(quote.dividend_yield), date, expiry
            ),
        )
        count, multiplier = instrument.number_of_options, instrument.multiplier
        return {
            "expiration_date": expiry,
            "strike_price": strike,
            "option_style": style,
            "number_of_options": 1.0 if count is None else _number(count, "number_of_options"),
            "multiplier": 1.0 if multiplier is None else _number(multiplier, "multiplier"),
        }

    def price(self, instrument: EqOption, date: dt.date, market: Market) -> Money:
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
            snapshot.curve(quote.currency),
            Curve.flat(quote.dividend_yield),
        )
        size = _direction(instrument) * instrument.number_of_options * instrument.multiplier
        return Money(size * value, quote.currency)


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

    def resolve(self, instrument: FXOption, date: dt.date, market: Market) -> dict[str, Any]:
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
            lambda: _forward(spot, snapshot.curve(quote_currency), snapshot.curve(base), date, expiry),
        )
        amount = instrument.notional_amount
        return {
            "expiration_date": expiry,
            "strike_price": strike,
            "notional_currency": currency,
            "notional_amount": 1.0 if amount is None else _number(amount, "notional_amount"),
        }

    def price(self, instrument: FXOption, date: dt.date, market: Market) -> Money:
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
            snapshot.curve(quote_currency),
            snapshot.curve(base),
        )
        amount = instrument.notional_amount
        if text(instrument.notional_currency) == quote_currency:
            amount /= instrument.strike_price
        return Money(_direction(instrument) * amount * value, quote_currency)


def fx_pair(instrument: FXOption) -> str:
    pair = str(instrument.pair or "").replace("/", "").replace(" ", "").upper()
    if len(pair) != 6:
        raise UnsupportedError(f"pair={instrument.pair!r} is not supported: use a pair such as EURUSD")
    return pair


class SwapConvention(NamedTuple):
    index: Callable[[ql.YieldTermStructureHandle], ql.OvernightIndex]
    settlement_days: int
    payment_lag: int
    day_count: ql.DayCounter


_TONA = getattr(ql, "Tonar", None) or ql.Tona  # renamed in newer QuantLib releases

SWAP_CONVENTIONS = {
    "USD": SwapConvention(ql.Sofr, 2, 2, ql.Actual360()),
    "EUR": SwapConvention(ql.Estr, 2, 1, ql.Actual360()),
    "GBP": SwapConvention(ql.Sonia, 0, 0, ql.Actual365Fixed()),
    "JPY": SwapConvention(_TONA, 2, 2, ql.Actual365Fixed()),
}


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

    def resolve(self, instrument: IRSwap, date: dt.date, market: Market) -> dict[str, Any]:
        _swap_type(instrument)
        if instrument.termination_date is None:
            raise UnsupportedError("termination_date is required")
        convention = _swap_convention(instrument)
        calendar = convention.index(ql.YieldTermStructureHandle()).fixingCalendar()
        if instrument.effective_date is None:
            today = calendar.adjust(to_ql(date))
            effective = to_py(calendar.advance(today, convention.settlement_days, ql.Days))
        else:
            effective = _to_date(instrument.effective_date, date, calendar)
        amount = instrument.notional_amount
        values = {
            "effective_date": effective,
            "termination_date": _to_date(instrument.termination_date, effective, calendar),
            "notional_amount": 1.0 if amount is None else _number(amount, "notional_amount"),
        }
        rate = instrument.fixed_rate
        if rate is None or (isinstance(rate, str) and rate.strip().upper() == "ATM"):
            values["fixed_rate"] = self.par_rate(instrument.clone(**values, fixed_rate=0.0), date, market)
        else:
            values["fixed_rate"] = _number(rate, "fixed_rate")
        return values

    def price(self, instrument: IRSwap, date: dt.date, market: Market) -> Money:
        currency = text(instrument.notional_currency)
        if date >= instrument.termination_date + dt.timedelta(days=10):
            return Money(0.0, currency)
        return Money(self._swap(instrument, date, market).NPV(), currency)

    def par_rate(self, instrument: IRSwap, date: dt.date, market: Market) -> float:
        return self._swap(instrument, date, market).fairRate()

    def _swap(self, instrument: IRSwap, date: dt.date, market: Market) -> ql.OvernightIndexedSwap:
        convention = _swap_convention(instrument)
        currency = text(instrument.notional_currency)
        ql.Settings.instance().evaluationDate = to_ql(date)
        discount = curve_handle(market.at(date).curve(currency), date)
        index = convention.index(discount)
        self._set_fixings(index, instrument, date, market, currency)
        swap = ql.MakeOIS(
            ql.Period(),
            index,
            instrument.fixed_rate,
            effectiveDate=to_ql(instrument.effective_date),
            terminationDate=to_ql(instrument.termination_date),
            nominal=instrument.notional_amount,
            swapType=_swap_type(instrument),
            paymentLag=convention.payment_lag,
            fixedLegDayCount=convention.day_count,
            discountingTermStructure=discount,
        )
        return swap

    @staticmethod
    def _set_fixings(
        index: ql.OvernightIndex, instrument: IRSwap, date: dt.date, market: Market, currency: str
    ) -> None:
        """Past overnight fixings are implied by the short end of the curve on each past date."""
        index.clearFixings()
        calendar = index.fixingCalendar()
        day = calendar.adjust(to_ql(instrument.effective_date), ql.Preceding)
        last = min(to_ql(date), to_ql(instrument.termination_date))
        while day < last:
            past = to_py(day)
            following = calendar.advance(day, 1, ql.Days)
            short_end = curve_handle(market.at(past).curve(currency), past)
            fixing = short_end.forwardRate(day, following, index.dayCounter(), ql.Simple).rate()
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
