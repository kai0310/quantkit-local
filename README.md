# quantkit-local

**Run [gs-quant](https://github.com/goldmansachs/gs-quant) pricing, risk and backtests on your own machine, without a Goldman Sachs account.**

gs-quant is open source, but its pricing runs on Goldman Sachs servers, and access is for institutional clients:

```python
IRSwap("Pay", "10y", "USD", fixed_rate=0.035).price()
# MqUninitialisedError: GsSession is not initialised
```

quantkit-local plugs [QuantLib](https://www.quantlib.org/) into gs-quant's own provider interface. Your gs-quant code stays the same, and you supply the market data:

```python
import quantkit_local as qk
from gs_quant.instrument import EqOption, IRSwap
from gs_quant.risk import EqDelta, Price

qk.activate(qk.demo_market())  # made-up numbers, to try it out

IRSwap("Pay", "10y", "USD", notional_amount=10_000_000, fixed_rate=0.035).calc(Price)
EqOption(".SPX", "3m", "ATMF", "Call", "European").calc(EqDelta)
```

> **Unofficial.** Not affiliated with or endorsed by Goldman Sachs. Results will not match Goldman Sachs prices. For learning, research and prototyping, not for trading decisions.

## Install

Not on PyPI yet. From a clone of this repository (Python 3.10 or later):

```
pip install -e .
python examples/quickstart.py
```

## Use your own market data

Rates, vols and yields are decimals. Curves hold continuously compounded zero rates by maturity in years.

```python
import datetime as dt

market = qk.MarketData(
    equities={"AAPL": qk.EquityQuote(spot=200, vol=0.30, dividend_yield=0.005)},
    fx={"EURUSD": qk.FxQuote(spot=1.10, vol=0.08)},
    curves={"USD": qk.Curve({1: 0.040, 5: 0.037, 10: 0.039}), "EUR": qk.Curve.flat(0.022)},
)

with qk.local_pricing(market, date=dt.date(2026, 12, 22)):
    ...
```

For backtests with gs-quant's `GenericEngine`, pass one snapshot per date as a `qk.MarketHistory`. It never uses a later snapshot than the pricing date. See [`examples/backtest.py`](examples/backtest.py).

## What is supported

| Instrument | Model | Measures |
|---|---|---|
| `EqOption`, European and American | Black-Scholes, flat vol | `EqDelta` `EqGamma` `EqVega` `EqTheta` `EqSpot` |
| `FXOption`, European | Garman-Kohlhagen, flat vol | `FXDelta` `FXGamma` `FXVega` `FXSpot` |
| `IRSwap` against SOFR, ESTR, SONIA and TONA | One curve per currency | `IRDeltaParallel` `IRFwdRate` |

All of them support `Price`, `DollarPrice`, `resolve()`, `Portfolio` and `HistoricalPricingContext`.

**Anything else raises an error**, including instrument fields the engine would have to ignore, such as `premium` or `fee`. gs-quant itself returns an `ErrorValue`, which is easy to miss.

### Units

Risk follows the definitions in the gs-quant docstrings, which may not be the ones you expect:

| Measure | Meaning |
|---|---|
| `EqDelta`, `EqGamma` | Change for a **1%** move in spot, not a move of 1 |
| `EqVega` | Change for **1bp** of vol, not one vol point |
| `EqTheta` | Change over one calendar day |
| `FXDelta`, `FXGamma` | Per unit of spot |
| `FXVega` | Change for one vol point |
| `IRDeltaParallel` | Change for a 1bp parallel shift of the zero curve |
| `IRFwdRate` | Par rate, in percent |

`Price` is in the instrument's own currency. `DollarPrice` and risk are in USD, unless you ask for another currency, as in `EqDelta(currency="local")`.

### Simplifications

- `number_of_options`, `multiplier` and `notional_amount` default to 1.
- Relative option expiries skip weekends but not holidays.
- Past fixings of a swap that has already started are implied by the short end of the curve on each past date.
- There are no vol surfaces, discrete dividends, or separate discount curves yet.

## How it is tested

Prices and risk are checked against calculations that do not use the engine: closed-form Black-Scholes, swap cash flows discounted by hand, and a textbook value for American options. A `GenericEngine` backtest is checked against buying and selling the same trade by hand. Tests run with network access blocked.

```
pip install -e ".[dev]"
pytest
```

## License

Apache 2.0
