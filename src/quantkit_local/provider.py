"""The bridge between gs-quant's pricing machinery and the local engine."""

from __future__ import annotations

import datetime as dt
import logging
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import Any, ClassVar, NoReturn

from gs_quant.api.risk import GenericRiskApi
from gs_quant.base import Priceable, RiskKey
from gs_quant.instrument import Instrument
from gs_quant.markets import CloseMarket, HistoricalPricingContext, PricingContext
from gs_quant.risk import ErrorValue, FloatWithInfo, RiskRequest
from gs_quant.risk.results import PricingFuture
from gs_quant.session import GsSession

from .errors import LocalPricingError, UnsupportedError
from .market import Market, MarketView, to_date
from .measures import calculate
from .pricers import pricer_for, quantlib_state

_logger = logging.getLogger(__name__)


class LocalSession(GsSession):
    """Satisfies gs-quant's need for a session, and refuses to talk to any server."""

    def __init__(self) -> None:
        super().__init__("https://localhost.invalid")

    def _authenticate(self) -> None:
        pass

    def init(self, cookies: object = None) -> None:
        pass

    def is_internal(self) -> bool:
        return False

    def _refuse(self, *args: object, **kwargs: object) -> NoReturn:
        raise LocalPricingError(
            "this gs-quant feature calls the Goldman Sachs API, "
            "which needs a GsSession with your own credentials"
        )

    async def _refuse_async(self, *args: object, **kwargs: object) -> NoReturn:
        self._refuse()

    _get = _post = _put = _delete = _refuse
    _connect_websocket = _connect_websocket_raw = _refuse
    _get_async = _post_async = _put_async = _delete_async = _refuse_async


class QuantLibProvider(GenericRiskApi):
    """Prices with QuantLib. Use :func:`provider` to get a subclass bound to market data."""

    market: ClassVar[Market]

    @classmethod
    def populate_pending_futures(
        cls,
        requests: list,
        session: GsSession,
        pending: dict[tuple[RiskKey, Priceable], PricingFuture],
        **kwargs: Any,  # noqa: ANN401
    ) -> None:
        cache, is_async = kwargs.get("cache_impl"), kwargs.get("is_async")
        errors: list[Exception] = []
        for risk_key, instrument in [key for key in pending if key[0].provider is cls]:
            future = pending.pop((risk_key, instrument))
            try:
                result = cls._calculate(risk_key, instrument)
                if cache is not None:
                    cache.put(risk_key, instrument, result)
            except Exception as error:
                # Not set_exception(): gs-quant's combined futures would then wait for ever.
                errors.append(error)
                result = ErrorValue(risk_key, str(error))
                if is_async:  # raised on gs-quant's own thread, the exception would never be seen
                    _logger.error("%s of %r failed: %s", risk_key.risk_measure, instrument, error)
            future.set_result(result)
        if errors and not is_async:
            raise errors[0]

    @classmethod
    def build_keyed_results(
        cls, request: RiskRequest, results: Iterable | Exception
    ) -> dict[tuple[RiskKey, Priceable], Any]:
        raise NotImplementedError("results are set directly by populate_pending_futures")

    @classmethod
    def _calculate(cls, risk_key: RiskKey, instrument: Instrument) -> Instrument | FloatWithInfo:
        date, market_date = _dates(risk_key)
        market = MarketView(cls.market, market_date)
        pricer = pricer_for(instrument)
        with quantlib_state():
            resolved = instrument.resolved(pricer.resolve(instrument, date, market), risk_key)
            if risk_key.risk_measure.name == "ResolvedInstrumentValues":
                return resolved
            value, currency = calculate(risk_key.risk_measure, pricer, resolved, date, market)
        return FloatWithInfo(risk_key, value, unit={currency: 1} if currency else None)


def _dates(risk_key: RiskKey) -> tuple[dt.date, dt.date]:
    """The pricing date and the date of the market data. Rejects contexts that would otherwise be ignored."""
    if risk_key.scenario is not None:
        raise UnsupportedError("scenarios are not supported: price with different market data instead")
    if risk_key.params is not None and risk_key.params.csa_term:
        raise UnsupportedError("csa_term is not supported")
    market = risk_key.market
    if not isinstance(market, CloseMarket):
        raise UnsupportedError(
            f"{type(market).__name__} is not supported: supply market data for the pricing date"
        )
    date, market_date = to_date(risk_key.date), to_date(market.date)
    if market_date > date:
        raise UnsupportedError(f"pricing on {date} with the later market of {market_date} is not supported")
    return date, market_date


class _BlockContext(PricingContext):
    """The context of one ``local_pricing`` block.

    gs-quant enters the current context for every calculation and keeps its state on the object. Threads that
    share a block (``asyncio.to_thread``, ``contextvars.copy_context``) would reset each other's pricing date,
    so only one of them may be inside at a time.
    """

    _lock: threading.RLock

    def __new__(cls, *args: object, **kwargs: object) -> _BlockContext:
        # Not __init__(): PricingContext.clone() reads its signature
        context = super().__new__(cls)
        context._lock = threading.RLock()
        return context

    def __enter__(self) -> PricingContext:
        self._lock.acquire()
        try:
            return super().__enter__()
        except BaseException:
            self._lock.release()
            raise

    def __exit__(self, *exc_info: Any) -> None:  # noqa: ANN401
        try:
            super().__exit__(*exc_info)
        finally:
            self._lock.release()


def _set_path(contexts: Iterable[PricingContext]) -> None:
    """Replace gs-quant's stack of pricing contexts, innermost first."""
    while PricingContext.path:
        PricingContext.pop()
    for context in reversed(tuple(contexts)):
        PricingContext.push(context)


def provider(market: Market) -> type[QuantLibProvider]:
    """A pricing provider bound to ``market``, for ``PricingContext(provider=...)``."""
    return type("QuantLibProvider", (QuantLibProvider,), {"market": market})


def activate(market: Market) -> None:
    """Price every gs-quant instrument locally from now on. An existing GsSession is left in place.

    The market is set for the whole process, but gs-quant keeps its session per thread, so pricing on a new
    thread raises an error. Use :func:`local_pricing` there, and to price with several markets.
    """
    Instrument.PROVIDER = provider(market)
    if not GsSession.current_is_set:
        GsSession.current = LocalSession()


@contextmanager
def local_pricing(market: Market, date: dt.date | None = None) -> Iterator[None]:
    """Price locally inside the block only. Results are available straight away, not as futures.

    With ``date``, instruments are priced on that date with the market data of that date. Without it, the
    pricing date and market date are those of the surrounding context. gs-quant's default is to price today
    with the previous business day's close, until midnight in London.

    Blocks on different threads and in different asyncio tasks are independent. A new thread starts outside
    the block: open one there as well.
    """
    outer = PricingContext.current
    if date is None and isinstance(outer, HistoricalPricingContext):
        raise UnsupportedError("open the HistoricalPricingContext inside local_pricing, not around it")
    location = outer.market_data_location
    close: CloseMarket | None = outer.market
    if date is not None:
        date = to_date(date)
        # gs-quant refuses a market dated in the future, but lets the pricing date be a few days ahead
        close = CloseMarket(date, location, check=False) if date <= dt.date.today() else None
    block = _BlockContext(
        pricing_date=date or outer.pricing_date,
        market=close,
        market_data_location=location,
        csa_term=outer.csa_term,
        use_cache=outer.use_cache,
        is_async=False,
        provider=provider(market),
    )
    outer_path = PricingContext.path
    session = None if GsSession.current_is_set else LocalSession()
    try:
        # With a second context underneath, gs-quant refuses to replace the current one inside the block.
        # Replacing it would silently drop the provider.
        _set_path((block, PricingContext()))
        if session is not None:
            GsSession.push(session)
        yield
    finally:
        if session is not None:
            GsSession.pop()
        _set_path(outer_path)
