"""Price gs-quant instruments locally with QuantLib. Unofficial: not affiliated with Goldman Sachs."""

from .errors import LocalPricingError, MarketDataError, UnsupportedError
from .market import Curve, EquityQuote, FxQuote, MarketData, MarketHistory, demo_market
from .provider import activate, local_pricing, provider

__all__ = [
    "Curve",
    "EquityQuote",
    "FxQuote",
    "LocalPricingError",
    "MarketData",
    "MarketDataError",
    "MarketHistory",
    "UnsupportedError",
    "activate",
    "demo_market",
    "local_pricing",
    "provider",
]
