class LocalPricingError(Exception):
    """Base class for every error raised by quantkit-local."""


class UnsupportedError(LocalPricingError):
    """The instrument, field, risk measure or context is not supported by the local engine."""


class MarketDataError(LocalPricingError):
    """The market data needed for a calculation was not supplied."""
