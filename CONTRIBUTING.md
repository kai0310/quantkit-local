# Contributing

```
pip install -e ".[dev]"
pytest --cov
ruff check . && ruff format --check . && mypy
```

All of these must pass before a change is merged.

## Rules

- **Never return a number that may be wrong.** If a field, date or parameter cannot be handled, raise an error from `errors.py`.
- **Check new prices and risk against something else.** A closed formula, cash flows added up by hand, or a different numerical method. Comparing QuantLib with QuantLib is not a check.
- **A bug fix comes with a test that fails without it.** Do not loosen a tolerance to make a test pass.
- **Follow gs-quant's definitions and units.** If you cannot, write down the difference in [`docs/models.md`](docs/models.md).
- **No network access** in the library or the tests.
- Use made-up market data only. Do not commit data you are not allowed to publish.

## Good to know

- Read market data through the `MarketView` a pricer is given. It is what prevents look-ahead.
- Use QuantLib only inside `quantlib_state()`.
- gs-quant's provider interface may change between releases. The version limit in `pyproject.toml` is raised after the tests pass on the new release.

[`docs/roadmap.md`](docs/roadmap.md) lists larger features and what each one needs.
