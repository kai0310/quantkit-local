import datetime as dt
import socket

import pytest

import quantkit_local as qk

DATE = dt.date(2026, 12, 22)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a test tried to use the network")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


@pytest.fixture
def market():
    return qk.MarketData(
        equities={
            "SPX": qk.EquityQuote(5000.0, 0.2, 0.015),
            "SX5E": qk.EquityQuote(5000.0, 0.2, 0.015, currency="EUR"),
        },
        fx={"EURUSD": qk.FxQuote(1.10, 0.08), "USDJPY": qk.FxQuote(150.0, 0.10)},
        curves={c: qk.Curve.flat(r) for c, r in {"USD": 0.04, "EUR": 0.02, "JPY": 0.01, "GBP": 0.03}.items()},
    )


@pytest.fixture
def local(market):
    with qk.local_pricing(market, date=DATE):
        yield market
