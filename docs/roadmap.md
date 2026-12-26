# Roadmap

Nothing on this page exists yet. Each item lists what it needs before it can be trusted. The order is a suggestion: later items build on earlier ones.

| | Item | Market data needed | What has to be settled |
|---|---|---|---|
| 1 | Curves from market quotes | OIS par rates by tenor | Which instruments and conventions. Test: every input quote reprices to par |
| 2 | Risk by tenor (`IRDelta` buckets) | The quotes from item 1 | Bump quotes, not zero rates, to match gs-quant. Results are a `DataFrame` in gs-quant's column layout. Test: buckets add up to the parallel move |
| 3 | Separate discount and projection curves | A discount curve by collateral currency | How `csa_term` selects a curve. Needed before term-rate swaps such as EURIBOR |
| 4 | Vol surfaces | Vols by expiry and strike (equity) or delta (FX) | Interpolation without arbitrage, delta conventions by pair, and whether the surface moves with spot. The last one changes delta and gamma |
| 5 | Scenarios and stress tests | None | Mapping gs-quant's `CurveScenario`, `MarketDataShockBasedScenario` and `RollFwd` to changed snapshots. Unsupported shocks must stay errors |
| 6 | VaR and expected shortfall | At least a few hundred consistent daily snapshots | Full revaluation of a `Portfolio` over historical moves. Relative or absolute moves by asset class, missing days, and confidence in the tail estimate |
| 7 | Holiday calendars | Exchange and currency calendars | Option expiries skip weekends only. FX needs both currencies and the spot lag |
| 8 | More instruments | Depends | Easiest first: FX forwards, then caps and swaptions (need items 3 and 4). Discrete dividends for American options on single stocks |

## Speed

Each measure is priced on its own, one at a time. If that becomes a limit, the first steps are to resolve an instrument once for all its measures, and to run separate processes. Threads do not help, because QuantLib's evaluation date is shared.

## What would make it extensible

- New market data is a new field on `MarketData`, with a `with_...` method for bumps. `fixings` was added this way.
- A new instrument is a new `Pricer` in `PRICERS`.
- A new measure is a new row in `MEASURES`. Measures that return a table need `calculate` to return more than a number, which item 2 will have to add.
