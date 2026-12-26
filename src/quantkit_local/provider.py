"""The bridge between gs-quant's pricing machinery and the local engine."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import Any, ClassVar, NoReturn

from gs_quant.api.risk import GenericRiskApi
from gs_quant.base import Priceable, RiskKey
from gs_quant.instrument import Instrument
from gs_quant.markets import CloseMarket, PricingContext
from gs_quant.risk import FloatWithInfo, RiskRequest
from gs_quant.risk.results import PricingFuture
from gs_quant.session import GsSession

from .errors import LocalPricingError, UnsupportedError
from .measures import calculate
from .pricers import QL_LOCK, Market, pricer_for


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
    _get_async = _post_async = _put_async = _delete_async = _connect_websocket = _refuse_async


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
        cache = kwargs.get("cache_impl")
        for risk_key, instrument in [key for key in pending if key[0].provider is cls]:
            future = pending.pop((risk_key, instrument))
            try:
                result = cls._calculate(risk_key, instrument)
            except Exception as error:
                # gs-quant would return an ErrorValue here, which is easy to miss. Raise instead.
                future.set_exception(error)
                continue
            if cache is not None:
                cache.put(risk_key, instrument, result)
            future.set_result(result)

    @classmethod
    def build_keyed_results(
        cls, request: RiskRequest, results: Iterable | Exception
    ) -> dict[tuple[RiskKey, Priceable], Any]:
        raise NotImplementedError("results are set directly by populate_pending_futures")

    @classmethod
    def _calculate(cls, risk_key: RiskKey, instrument: Instrument) -> Instrument | FloatWithInfo:
        _check_context(risk_key)
        date = risk_key.date
        pricer = pricer_for(instrument)
        with QL_LOCK:
            resolved = instrument.resolved(pricer.resolve(instrument, date, cls.market), risk_key)
            if risk_key.risk_measure.name == "ResolvedInstrumentValues":
                return resolved
            value, currency = calculate(risk_key.risk_measure, pricer, resolved, date, cls.market)
        return FloatWithInfo(risk_key, value, unit={currency: 1} if currency else None)


def _check_context(risk_key: RiskKey) -> None:
    if risk_key.scenario is not None:
        raise UnsupportedError("scenarios are not supported: price with different market data instead")
    if risk_key.params is not None and risk_key.params.csa_term:
        raise UnsupportedError("csa_term is not supported")
    market = risk_key.market
    if not isinstance(market, CloseMarket):
        raise UnsupportedError(
            f"{type(market).__name__} is not supported: supply market data for the pricing date"
        )
    # gs-quant moves the close back over weekends and when today's close is not out yet
    if not dt.timedelta(0) <= risk_key.date - market.date <= dt.timedelta(days=5):
        raise UnsupportedError(
            f"pricing on {risk_key.date} with the market of {market.date} is not supported"
        )


def provider(market: Market) -> type[QuantLibProvider]:
    """A pricing provider bound to ``market``, for ``PricingContext(provider=...)``."""
    return type("QuantLibProvider", (QuantLibProvider,), {"market": market})


def activate(market: Market) -> None:
    """Price every gs-quant instrument locally from now on. An existing GsSession is left in place."""
    Instrument.PROVIDER = provider(market)
    if not GsSession.current_is_set:
        GsSession.current = LocalSession()


@contextmanager
def local_pricing(market: Market, date: dt.date | None = None) -> Iterator[None]:
    """Price locally inside the block only. Results are available straight away, not as futures."""
    previous = Instrument.PROVIDER
    Instrument.PROVIDER = provider(market)
    session = None if GsSession.current_is_set else LocalSession()
    context = PricingContext.current
    try:
        if session is not None:
            GsSession.push(session)
        if date is not None:
            PricingContext.current = PricingContext(pricing_date=date)
        yield
    finally:
        if date is not None:
            PricingContext.current = context
        if session is not None:
            GsSession.pop()
        Instrument.PROVIDER = previous
