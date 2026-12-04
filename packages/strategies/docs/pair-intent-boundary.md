# Pair price-intent boundary (`daily_pair_price_intents.v1` / `pair_price_intents.v1`)

Shared plugin discovery, trust-tier, and `assert_causal_conformance` rules are defined in [calendar-proof-plugins.md](calendar-proof-plugins.md).

## Opt-in & adapter scope

A `StrategyPlugin` opts into the pair price-intent proof path with a unique `family_id`, `supported_universes = {"pair_screen"}`, all three price fills (`next_open`, `next_close`, `reference_same_bar`), and either:

- `proof_adapter = "daily_pair_price_intents.v1"` with `requires_daily_bars = True` (daily only), or
- `proof_adapter = "pair_price_intents.v1"` with `requires_daily_bars = False` (daily and hourly).

Funding-only plugins use `carry_settlement_intents.v1` ([carry-intent-boundary.md](carry-intent-boundary.md)), not this adapter. Proof and search use the funded account's automatic per-entry sizing on the declared timeframes; plugin quantity claims are not accepted. Hourly proof excludes daily `SWAPRATE` rather than allocating it to intraday bars and cannot be interpreted as funding-inclusive P&L.

## `ScreenerInputs` & intent validation

The plugin receives a copied, synchronized complete priced analysis prefix (`ScreenerInputs`); auxiliary funding, benchmark, carry, and extra snapshot objects are withheld. Priced zero-volume rows remain visible so the strategy's signal state and delay are not changed by turnover. Each unit intent specifies `side`, entry/exit dates, near/far entry and exit fills, `signal` (`date`, `kind`, numeric `value`), and `reason`. `long_spread` is long near and short far; spread prices are RUB-normalized. Normalization multiplies each leg's price by its own RUB point value (`tick_value / tick_size`) and trades one contract per leg per unit. Cross-contract pairs (`MX/MM`, `GD/GN`) use the same unit-lot scaling: no fitted or notional-matching hedge ratio is applied, so a unit is not notional-neutral. Evidenced margin netting for such pairs is research tracked in #391.

The boundary validates both leg prices against market proxies, row eligibility and causal event order, failing closed on violations. Entry dates must be unique and ordered, but holding spans may overlap, several intents may share an exit, and an exit may coincide with a later entry. `end_of_sample` uses the final close as a non-executable mark (including for `next_open`). Plugin-supplied P&L, cost, quantity, funding and executable-volume claims are discarded; shared accounting applies the exact fill-bar volume cap.

## Accounting, funding & search

The proof path applies pair-data and evidence checks; capital and turnover enter only through per-fill accounting, since whole-window capital and V/C screens were retired by #413. For daily perpetual windows, the near-leg `FundingWindow` must resolve every priced analysis session through the training cutoff: published zero, estimated rate, and confirmed no-clearing days remain distinct, and unknown rates never become zero. For registry-confirmed dated pairs, funding is not applicable. Regular exits run before clearing; funding then applies to every accepted trade still live, including entries accepted on that row and terminal open marks. A priced zero-volume row can revalue, fund and exit exposure even though its entry cap is zero.

The funded account sets quantity and computes tariffs, capital, ledger, and summary. Parameter search preserves family ordering, deterministic seed derivation, and serial/multi-worker reproducibility across cohorts.
