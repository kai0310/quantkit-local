# Changelog

## Unreleased

### Fixed

- Blocks of `local_pricing` on several threads or asyncio tasks could use each other's market data.
- Threads sharing one `local_pricing` block could price on the wrong date.
- An error inside a `HistoricalPricingContext`, or with several measures at once, could hang for ever.
- `Curve` did not hold the zero rate flat after the last maturity, as documented. **Prices beyond the last maturity of a curve change.**
- An explicit market date, as in `PricingContext(date, market=CloseMarket(...))`, was ignored.
- QuantLib's evaluation date was left changed, and past fixings of SOFR, ESTR, SONIA and TONA stored by other code were deleted.
- `EqVega` failed for vols of 0.1% or less. FX delta and gamma were inaccurate just before expiry.
- `EqTheta` on the expiry date was minus the payoff. It is now zero.
- NaN and infinite inputs, a strike of `0%`, and curves with two maturities on the same day were accepted.
- A par rate could not be calculated for a swap with zero notional.
- Swaps whose end date fell on a holiday had an extra coupon period of a few days. `resolve()` now returns the end date before it is moved to a business day.
- pandas `Timestamp` dates failed.

### Added

- `ParCurve`: curves built from par swap rates. `IRDeltaParallel` then moves the par rates, not the zero rates. Results with `Curve` do not change.
- `Fixings` and `MarketData(fixings=...)`: published overnight rates for swaps that have already started.
- `MarketData(as_of=...)`: refuses to price with a market date before the date of the data.
- Type information for type checkers.

### Changed

These may need changes in your code:

- Pricing today without `local_pricing(date=...)` uses the previous business day's snapshot of a `MarketHistory` until midnight in London, as gs-quant does. It used today's.
- Inside a `with PricingContext()` block, an error is raised at the end of the block, not by `future.result()`. With `is_async=True` the result is an `ErrorValue`.
- `local_pricing` always gives results straight away, even inside an entered `PricingContext`. It cannot be opened inside a `HistoricalPricingContext` without a date.
- `PricingContext.current` cannot be replaced inside a `local_pricing` block. Use `with PricingContext(...)`.
- Market data cannot be changed after it is created, and invalid data is refused: currency codes that are not three capital letters, a pair quoted both ways round, and maturities over 100 years.
- Errors from QuantLib are raised as `LocalPricingError`, not `RuntimeError`.

## 0.1.0

First version. Not released on PyPI.
