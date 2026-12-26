# Models, units and limits

Nothing here has been compared with Goldman Sachs prices. The checks are against formulas and independent calculations. Do not use the results for trading or official valuation without your own validation.

## Curves

`Curve` holds continuously compounded zero rates $z(t)$, Act/365, with $t$ in years rounded to whole days.

- Discount factor: $e^{-z(t)\,t}$.
- Between maturities, $z$ is linear in $t$.
- Before the first and after the last maturity, $z$ is constant.

The zero rate is continuous but its slope is not, so **the instantaneous forward rate jumps at every maturity**. After the last maturity the forward equals the last zero rate. On a rising curve that is a drop. If you price beyond your last maturity, supply a longer curve.

Negative rates are allowed. A curve steep enough to give negative forwards is also accepted and is not reported.

### From par swap rates

`ParCurve` holds par rates of overnight index swaps by tenor, in weeks, months or years. The zero rates are solved for one tenor after another, so that a new swap of that tenor, priced exactly as an `IRSwap` is priced here, has the quoted par rate. Each quote gives one zero rate, on the last payment date of its swap. Between and beyond them the rules above apply.

- **The curve is built for the pricing date**, whatever the date of the quotes. If you price today with yesterday's quotes, they are treated as today's.
- Swap conventions are those in [Swaps](#swaps). Deposits, futures and meeting dates are not supported as inputs.
- The result can differ from a curve built with QuantLib's own `OISRateHelper`, whose swap dates are not always the same as here around weekends and month ends. Over 1,440 par rates on difficult dates, 352 differed with QuantLib 1.44.1, by up to 1bp, and 14 with 1.40, by up to 0.013bp. Which of them is closer to market practice has not been checked.
- Before the first maturity the zero rate is flat, so the overnight rate comes from the shortest quote. Include a short one, such as `1w`, if that matters.
- Quotes that no curve fits, or two that end on the same day, are an error.

## Options

| | Model | Method |
|---|---|---|
| European `EqOption` | Black-Scholes-Merton, continuous dividend yield | Closed form |
| American `EqOption` | The same | Finite differences, 200 time steps by 400 spot steps |
| `FXOption` | Garman-Kohlhagen, both rates from the currency curves | Closed form |

- One vol per underlier, for all strikes and expiries.
- Time is in whole calendar days, Act/365. There is no time of day.
- The payoff is discounted from the expiry date. There is no settlement lag, for the option or for spot.
- On the expiry date the value is the payoff. After it, the value is zero.
- American prices are not exact. With spot at 100, the largest error found was 0.013, against a grid five times finer in both directions (54 options, up to two years, vols of 10% to 80%).

## Swaps

`IRSwap` is a fixed rate against the compounded overnight rate: SOFR, ESTR, SONIA or TONA. Coupons are annual, with one short period if needed. A tenor such as `10y` gives an end date that may fall on a holiday. Coupon dates are then moved to a business day. The same curve projects and discounts.

- Cash flows on the pricing date itself are not counted.
- **Past overnight rates** come from `fixings` if there are any for the currency. Then every business day must be present, or the price is an error. Without `fixings`, each past rate is implied by that day's curve.
- An overnight rate is published on the next business day, so a fixing dated on the market date or later is ignored and implied from the curve.
- `IRFwdRate` of a swap that has started is the fixed rate that makes the remaining value zero, including what has accrued.

## Risk

Risk is a central difference between two full revaluations, unless noted. The strike and dates are fixed first, so a bump never moves an at-the-money strike.

| Measure | Definition here | Difference from the gs-quant docstring |
|---|---|---|
| `EqDelta` | $(V(1.01S) - V(0.99S)) / 2$ | None known |
| `EqGamma` | $V(1.01S) - 2V(S) + V(0.99S)$ | None known |
| `EqVega` | $\partial V/\partial\sigma \times 0.0001$ | None known, with one flat vol |
| `EqTheta` | $V(\text{tomorrow}) - V(\text{today})$, same spot, vol, and zero rates by time to maturity. Zero from the expiry date on | The docstring does not say what is held constant |
| `FXDelta`, `FXGamma` | First and second derivative by spot | See below |
| `FXVega` | $\partial V/\partial\sigma \times 0.01$ | gs-quant moves the ATM quotes behind a vol surface. Here there is one flat vol |
| `IRDeltaParallel` | Half the difference between 1bp up and 1bp down on every rate supplied, with the curve built again | With `ParCurve`, the par swap rates move, as in the docstring. Which instruments Goldman Sachs builds its curves from is not known here. **With `Curve`, the zero rates move, which gives a different number** |

`EqVega` and `FXVega` use a bump proportional to the vol, so they work at any positive vol. Risk of American options also carries the error of the grid.

**Currency.** Risk is in USD by default, as in gs-quant, and `currency="local"` gives it in the instrument's currency. Conversion uses the spot rate. When the bumped pair is also the conversion rate, its move is included: the `FXDelta` of a USDJPY option in USD is the derivative of $V_{JPY}(S)/S$, not $V'_{JPY}(S)/S$. For the usual hedge ratio of the option itself, ask for `currency="local"`.

An FX rate is read from the pair or its inverse. It is not derived from two other pairs, and quoting a pair both ways round is an error.

## Dates

A calculation has a *pricing date*, from which time is measured, and a *market date*, whose data is used. No calculation reads a snapshot dated after the market date. A market date after the pricing date is an error.

`MarketData` on its own has no date and is used for any date you ask for. Set `as_of` to make pricing with an earlier market date an error. Where the data comes from, and whether it was really known on the date you give it, is up to you.

## Shared state

QuantLib keeps the evaluation date and past fixings for the whole process. quantkit-local takes a lock, restores the evaluation date and settings after each calculation, and stores fixings under its own index names. Your own QuantLib code on *another thread* does not take that lock, and may see the changed evaluation date during a calculation. Use a separate process if you need both at once.
