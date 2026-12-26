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

Rates, vols and yields are decimals. `Curve` holds continuously compounded zero rates by maturity in years.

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

If you have par swap rates instead of zero rates, use `ParCurve`. It works for USD, EUR, GBP and JPY:

```python
qk.MarketData(curves={"USD": qk.ParCurve({"6m": 0.040, "1y": 0.039, "5y": 0.037, "10y": 0.039})})
```

A new swap of each tenor is then worth zero at its rate, and `IRDeltaParallel` moves these rates, as the gs-quant docstring describes. See [`examples/par_curve.py`](examples/par_curve.py).

For backtests with gs-quant's `GenericEngine`, pass one snapshot per date as a `qk.MarketHistory`. See [`examples/backtest.py`](examples/backtest.py). A date without a snapshot, such as a holiday, uses the latest earlier one, up to `max_age_days` (5) old. Later snapshots are never used.

**Which day's data is used?** `local_pricing(market, date=d)` prices on `d` with the data of `d`. If you leave out the date, or open a `PricingContext` of your own, gs-quant decides: past dates use the data of that date, and **today uses the previous business day's close**, until midnight in London. An explicit `PricingContext(date, market=CloseMarket(...))` is respected.

A snapshot cannot be changed after it is created. Use `market.with_equity(...)`, `with_fx(...)` or `with_curve(...)` to get a changed copy.

### Threads and asyncio

`local_pricing` blocks on different threads or in different asyncio tasks do not affect each other. A new thread starts outside the block, so open one there too. `activate` is for scripts and notebooks that use one thread: gs-quant raises an error on a new thread, which has no session. QuantLib calculations run one at a time, so threads do not make pricing faster.

## What is supported

| Instrument | Model | Measures |
|---|---|---|
| `EqOption`, European and American | Black-Scholes, flat vol | `EqDelta` `EqGamma` `EqVega` `EqTheta` `EqSpot` |
| `FXOption`, European | Garman-Kohlhagen, flat vol | `FXDelta` `FXGamma` `FXVega` `FXSpot` |
| `IRSwap` against SOFR, ESTR, SONIA and TONA | One curve per currency | `IRDeltaParallel` `IRFwdRate` |

All of them support `Price`, `DollarPrice`, `resolve()`, `Portfolio` and `HistoricalPricingContext`.

**Anything else raises an error**, including instrument fields the engine would have to ignore, such as `premium` or `fee`. gs-quant itself returns an `ErrorValue`, which is easy to miss. Inside a `with PricingContext()` block the error is raised at the end of the block. The one exception is `PricingContext(is_async=True)`, where the result is an `ErrorValue` and the error is logged.

### Units

Risk follows the definitions in the gs-quant docstrings, which may not be the ones you expect:

| Measure | Meaning |
|---|---|
| `EqDelta`, `EqGamma` | Change for a **1%** move in spot, not a move of 1 |
| `EqVega` | Change for **1bp** of vol, not one vol point |
| `EqTheta` | Change over one calendar day, with the market unchanged |
| `FXDelta`, `FXGamma` | Per unit of spot |
| `FXVega` | Change for one vol point, at the current rate of change |
| `IRDeltaParallel` | Change for a 1bp move in every rate you supplied: par swap rates with `ParCurve`, zero rates with `Curve` |
| `IRFwdRate` | Par rate, in percent |

`Price` is in the instrument's own currency. `DollarPrice` and risk are in USD, unless you ask for another currency, as in `EqDelta(currency="local")`.

[`docs/models.md`](docs/models.md) has the exact definitions, and where they differ from gs-quant.

### Simplifications

- `number_of_options`, `multiplier` and `notional_amount` default to 1.
- Relative option expiries skip weekends but not holidays.
- Past overnight rates of a swap that has already started come from `MarketData(fixings={"USD": qk.Fixings({date: rate})})`. Without them they are implied by the curve on each past date.
- There are no vol surfaces, discrete dividends, or separate discount curves yet. See the [roadmap](docs/roadmap.md).

## How it is tested

Prices and risk are checked against calculations that do not use the engine: closed-form Black-Scholes, swap cash flows discounted by hand, and a binomial tree for American options. Put-call parity, no-arbitrage bounds and similar properties are checked on generated inputs. A `GenericEngine` backtest is checked against buying and selling the same trade by hand. Tests run with network access blocked.

```
pip install -e ".[dev]"
pytest --cov
```

See [CONTRIBUTING.md](CONTRIBUTING.md) and [CHANGELOG.md](CHANGELOG.md).

## License

Apache 2.0
