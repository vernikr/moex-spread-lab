# Unified execution proof (`/`, `/proof`)

The local workbench evaluates ordinary pairs and native calendar spreads on cached historical price proxies. It never reconstructs executable fills, reconciles a broker account or models a shared-capital basket: prices are candle/settlement proxies (A-05/A-06/A-08), and there is no broker connection or executable-return claim.

## Homepage, automatic parameters and stability lamps (2026-11-18)

`/` and `/proof` serve the same screen and deep links.

### Scope and compatibility

- Click a name to inspect its chart; check its box to include it in strategy search. Checks survive switching assets; asset/family boxes cascade with a mixed state for partial subtrees. Upper **Все** controls the catalog, lower **Все** the open asset. No checks means exactly the open window; an unchecked focus is never silently added. The first check initializes a shared parameter editor whose vector and strategy stay pinned while browsing; clearing all checks restores the per-leaf editor.
- Search chooses **one common strategy and one common vector** for all checked windows, never per-window winners. `mean_reversion.lookback` maps to calendar `zscore_mean_reversion.window`; thresholds share intersecting stepped domains. Pair and calendar MR share next-open (default), next-close and explicitly diagnostic same-bar close fills; carry and RUONIA do not cross universes. Carry participates under its own compulsory `same_day_settlement` even with a delayed or same-bar reference fill. Size and slippage are never search axes.
- `POST /api/proof/optimize` accepts the focused request with `optimize_strategy: true` plus optional `targets` (unique `{universe, pair}` / `{universe, asset, pair}`); an empty array uses the focus. Preflight every candidate family on the fixed cohort, skipping an incompatible family, not its valid windows. Only a window rejected by every applicable family may be proposed for removal: **before** changing checks, `selection_requires_confirmation` returns exclusions, reasons and the remaining count with zero trials. Disjoint incompatibilities return `no_common_strategy`; Cancel/Escape leaves the selection unchanged, and a trial-level failure does **not** authorize removing a window.
- **Retired pre-screens (#413).** Whole-window V/C admission checks and their settings-dialog switches are removed. `ResearchSettings` and report metadata use `research-settings.v2` without `allow_failed_volume` / `allow_failed_capital`. Old on-disk settings (unmarked or v1) are read without rewriting; retired keys are dropped while active preferences are preserved. The next valid save writes only active fields. API writes and overrides reject retired fields and old schema markers; unknown settings and invalid active values still fail closed. This migration does not grant trading authority or relax required-data/account checks.

### Selection, accounting and evidence

- [BR-10](../../../docs/stages/04-requirements.md): **Настройки → Доля истории для проверки** is one persistent 0–50% preference, default 0 (`GET/POST /api/settings`; ignored `data/analytics/research-settings.json`). Old split-only files keep their share with one slippage tick and RUB 30,000 capital, without a read-time rewrite. Snapshot all preferences once per request and split **each window's own eligible sessions**: at 0% score full training, otherwise reserve the last `max(1, floor(n × percent / 100))` sessions; journal-only rows do not consume the share.
- Each window starts an independent account with the global `initial_capital_rub` (default RUB 30,000): free cash sits in LQDT, posted margin earns nothing until released, ledger P&L includes costs and funding, and the benchmark is fully invested in LQDT. For `d` elapsed days, score `100 × [(V_end/V_start)^(365/d) − (LQDT_end/LQDT_start)^(365/d)]` pp/yr; positive sub-year spans are annualized **projections**.
- The objective is the **arithmetic mean** of annualized excesses over the fixed cohort; an idle LQDT-only book contributes zero with full weight, and missing/unmeasurable training prunes the proposal rather than scoring zero. The former 10k/15k LQDT-relative limits **no longer veto**: a book behind LQDT stays admissible and is scored by its measured excess, risk path visible.
- Run Optuna **TPESampler** independently per compatible family: 8 startup trials, **80 proposals per family**, seeded from the global **Сид** (`random_seed`): non-zero is used verbatim and reproduces the run; `0` draws one fresh base seed per run, each family deriving its own child seed. Integer windows, 0.1 threshold steps, `exit_z < entry_z`; apply the maximum admissible tested proposal, preferring the current vector on an in-family exact tie, then the first tied proposal, then the current family, then declared order.
- **Only after selection**, measure the rule on each continuous full ledger; validation begins at the last training mark without resetting cash, positions, costs or funding. The group result shows members, their rates, the equal-weight training mean and the labelled result-period mean; a missing validation rate leaves the mean unavailable.
- **Lamps are diagnostics, not vetoes.** Probe ±1/±2 feasible input steps, training only; `100 × clamp(worst neighbor / center, 0, 1)`, green ≥70, amber ≥40. With checks, lamps profile the common vector by averaging member annualized excesses at each point. Absent exposure, <24 training sessions or unavailable evidence leaves a lamp unscored; probes are not Optuna proposals.
- `POST /api/proof/plateau` probes an explicit strategy/vector on `targets` without Optuna, trial logs or a focus instrument; navigation replays only the inspected chart and cannot restart group lamps. A request with `scope=single` and one ordinary proof selection computes the same single-window lamps as a full report; it returns settings metadata and `plateau` without a group.
- `proof-search.v4` records family identity/fill per proposal, `selected_strategy` / `selected_fill`, fixed targets, per-family budget/status/best scores, rank score, member scores in canonical order (or pruning reason) and dated evaluation metadata in ignored `data/analytics/proof-searches.jsonl`. Calendar data and member snapshots are reused per request; optimize/checked-plateau requests permit 192 KiB and ≤1024 targets, the window table 192 KiB and ≤128 requests. Calls omitting `optimize_strategy` retain the 40-trial active-family `proof-search.v3` path; `price_fill` records the fill convention for a carry draft and is never searched.

## Window table, signal lines and reference fills (2026-11-18)

- The lower selector shows ticker-free **Период / Сд. / п.п./г** rows sorted by actual end/start dates descending; periods are one-line `yyyy.mm-yyyy.mm` with full dates in the title. The retired V/C columns and ledger-summary badges are absent; a blue download arrow marks missing local data.
- **Сд.** counts accepted entries across the whole current simulation, including open-at-end positions. **п.п./г** is the exact evaluation's annualized excess over LQDT: validation when enabled, otherwise training. A genuine zero stays zero; pending/unmeasurable results are dashes with reasons. Each row is an independent account, never the cohort mean or a stale search winner.
- `POST /api/proof/windows` reuses `StudyWindow.report(seed)` without optimization, mutation or preference writes; it snapshots settings/benchmark once and returns per-row counts, evaluation, selection and run ID, not full ledgers. Invalid data/parameters fail that row; identity/list/duplicate errors reject the request.
- The raw spread pane starts **expanded**, independent of the normalization selector. Thin buy/sell curves are the strategy's **entry thresholds at the signal bar's close** — not bands, exit rules or fill prices. `buy_level` / `sell_level` use raw price units; `_rel` fields divide by that signal date's far-leg value ×100. Warm-up, zero-volume and zero-deviation rows have no bands.
- Pair MR uses the engine's previous-window population deviation; native MR uses sample deviation in RUB, excluding the current bar for delayed fills but including it in same-bar reference mode, converted by that date's RUB point value including FX. RUONIA boundaries invert `dev_pp` at ±`threshold_pp`, using `near_price × 91 / 365 / 100` raw points per rate percentage point. Transforms never feed thresholds or strategies.
- `next_open` = one eligible-bar delay/open, `next_close` = one eligible-bar delay/close, `reference_same_bar` = zero-delay/close. The ordinary-pair adapter and common cohort forward all three, including CNYRUBF and GLDRUBF; zero-delay analytics stay restricted to `diagnostic_only` close fills. Same-bar signals already use the close, so they are not achievable post-signal fills.
- `execution_reference` marks proof/selection/evaluation, group summaries and live-profile metadata; tooltips, summaries and CSV warn these are **reference results, not executable-return evidence**.

## Automatic per-entry size and global slippage (2026-11-18)

- The workbench sends `sizing=max_affordable`, never manual contracts. `position_sizing.py` replays unit **signal intents** through one funded account per window. Before each entry take the largest whole number of spreads within `max(0, min(initial_capital_rub, last observable wealth + an earlier same-row exit P&L − exit costs))`; fix the quantity until exit. Losses shrink the next trade; profits never expand the original authority; there are no top-ups, collateral or former 50-contract ceilings. An unaffordable intent is an explained skip with zero exposure, retried only at the next declared entry.
- Affordability covers actual margin and rounded entry costs **plus one exit side at entry prices** — never eventual exit prices or full-window maximum margin. Pair margin uses the validated two-leg snapshot; native-calendar margin uses fill-leg prices and the reference margin rate. Missing/nonpositive/nonfinite terms are errors, not unlimited financing.
- Sizing policy `max-affordable.v5` keeps the v3 removal of the old 3× margin multiplier and VM/uncertainty stress reserves in Python and C99, makes the negative-free-cash entry pause **reversible** (v4): entries resume once free cash recovers, and (v5, #468) values money at every fill at the day's LQDT close mark. Ordinary margin/cost affordability and actual cash-shortfall checks remain. It is not a replacement capital/negative-limit model or a guarantee of sufficient market liquidity.
- Actual fees/funding, posted margin, free cash and wealth drive replay and scoring; funding belongs only to accepted held exposure. New entries pause on **negative free cash only** — the former 10k/15k pause is removed — and historical funding shortfalls invalidate scoring, never inject money.
- **Настройки → Проскальзывание** is the only slippage control: 0–10 ticks, default 1, persisted as `slippage_ticks`; it applies to every strategy/window — once per side for a native spread, per leg/side for a pair. Changes invalidate proofs, searches and lamps and notify other tabs; slippage is never optimized or sensitivity-varied.
- `selection.quantity=null` with `selection.sizing=max_affordable` identifies the policy; native strategy parameters stay separate from `strategy_conventions`. Journal badges, tooltips and CSV (`contracts_held`, `entry_contracts`, `exit_contracts`) show actual sizes. Since 2026-12-03 (#499) `max_affordable` is the **only** sizing policy: an omitted `sizing` resolves to it, and a request carrying `quantity` fails closed with an explicit error instead of silently trading a fixed size. Archived fixed-size payloads remain readable but are never re-created.

## Global capital and quieter results (2026-11-18)

- **Настройки → Капитал · ₽** is one project-wide research assumption, `initial_capital_rub`, default **30,000**, stored with the split/screens/slippage. The UI/API accept RUB **0.01–1,000,000,000** with at most two decimals; the bound is an implementation guard, not funding approval. Invalid types and out-of-range values are rejected without replacing the file; old files get the default.
- One immutable settings snapshot drives all members/trials/probes/replays of a request; the same per-window setting is **not** a shared-basket allocation. Changing capital invalidates proofs, window readings, profiles and searches, recalculates quantities and margin percentages, preserves the checked cohort/strategy/execution and notifies other tabs; request keys and version guards discard late old-budget responses. Neither capital nor fill is an Optuna dimension.
- This changes a **research hypothesis** only: no pilot funding, emergency-money, fixed RUB 5k/10k/15k boundary or broker-authority relaxation, and no automatic top-up or loss relaxation.

## Global random seed and removed benchmark-relative limits (2026-11-20)

- **Настройки → Сид случайности** is one project-wide preference, `random_seed`, default **0**, stored with the other settings. The UI/API accept an integer **0–2,147,483,647**; other types and out-of-range values are rejected without replacing the file; old files get the default.
- The seed is the base for **every** random choice in the project, today the Optuna TPESampler proposals: non-zero reproduces the run; `0` draws one fresh base seed per run, so repeated runs may differ while one run stays internally consistent. The drawn value is reported as `seed_used` beside `seed`, so any run can be replayed by pinning it.
- The **10k excess-drawdown and 15k shortfall limits relative to LQDT no longer reject a strategy**: not in proof search, not in the retired S2 grid, and no longer pausing replay entries. A candidate behind LQDT stays admissible and is scored by its measured excess; drawdown, shortfall and the free-cash path stay visible. Only **negative free cash** stops new entries, and since `max-affordable.v4` that pause is reversible — entries resume once free cash is back above zero; a cash shortfall still invalidates scoring and never injects money.
- These are **research-hypothesis changes only**: no change to pilot funding, emergency-money rules, fixed RUB 5k/10k/15k boundaries, broker authority or any executable-return statement.

## Reversible free-cash gating, deficit-path TWR and the free-capital pane (2026-12-01)

- Sizing `max-affordable.v4` made the free-cash pause reversible; `v5` keeps it. The entry budget stays `min(initial_capital_rub, last settled wealth plus an earlier same-row exit net of costs)`; when free cash is negative new entries are skipped, held positions are marked and kept until their exit, and entries **resume automatically** once free cash is above zero again — the veto is a state, not a permanent disqualification. Money availability (`max-affordable.v5`, #468): at every fill — `next_open`, settlement, `next_close`, same-day and reference same-bar alike — the settled free cash accrues the day's LQDT growth (the day's close mark) before sizing. For `next_open` that close is not yet published at the fill; this formal look-ahead is an owner decision accepted because LQDT barely moves within a day (`docs/decisions.md`), and it can only shift sizing at the one-spread boundary by about one day of LQDT yield on free cash. Posted margin stays nominal — it is not invested in LQDT (A-11) — a negative free balance never accrues growth, and the day's growth is booked into the account exactly once, in `append_row()` after the bar's fills (identical arithmetic in Python and C99).
- Evaluation `annual-excess.v2` replaces the null-rate shortfall veto with a **stepwise exact-cover TWR on the deficit path**. Each step repays cash deficits from future wealth only up to the active margin floor — covering variation-margin needs before margin release — with a C1-smooth above-floor decay instead of a -100 % cliff. When no step breaches the floor, the annualization bypasses the factors entirely and equals the old endpoint ratio bit-exactly. The matched-LQDT ruble excess subtracts the virtual top-up hurdle `H` on the same dates: `X = (V_b − H_b) − (V_a − H_a)·(P_b/P_a)`. Shortfall windows therefore show **finite `п.п./г` rates** in the window table and the period result, with `account_checks` diagnostics (shortfall rows, first shortfall date, minimum free cash, underwater episodes with longest bar/session runs, maximum virtual top-up) in the tooltips; one shared wording renders them in the window table and the period result.
- The **Free Capital pane** (`СВОБОДНЫЙ КАПИТАЛ`) is a default-collapsed chart pane after the cumulative pane (ordinals 7/8 depending on the funding pane). It plots the replayed daily `free_cash_rub` as a `BaselineSeries` anchored at 0 ₽ — green above the line, red deficit fill below — synced with all sibling panes. Hovering a bar shows its free cash; hovering an underwater bar adds that episode's start, end (or «конец окна» if still underwater at the window end), session/bar count, calendar span, recovery date and the episode minimum with its timestamp. Third-party plugin payloads whose ledger has no per-day free cash omit the pane.
- The virtual top-up hurdle is a **measuring device over the research account's own cash path**, not cash: it never injects funds, never authorizes a transfer (A-02) and never relaxes the loss basis (A-04). Pilot funding boundaries, emergency-money rules and broker authority are unchanged.
- Two ruble excess figures are shown, and they differ on purpose. **«Сверх LQDT (счёт)»** (period result, `evaluation.result.excess_rub`) is the matched-LQDT excess of the whole account curve, `X` above. **«Сверх LQDT (сумма сделок)»** (summary tile, `summary.excess_over_lqdt_rub`) is the trade-sum estimate `net_rub − lqdt_on_margin_rub − H_end`, which charges LQDT only on each trade's entry margin. With a flat LQDT mark they are equal, whether or not the account goes underwater. They diverge only through LQDT growth on free cash and the virtual top-up hurdle, so the account card is the one that answers "did this beat LQDT".

## Strategy search and unavailable returns (2026-11-18)

Under the superseded `annual-excess.v1` the ten cached CNYRUBF MR/reference windows were reconciled against their proofs: all seven traded null-rate windows had actual negative modeled free cash (CRU6 first shortfall 2025-07-10, minimum −RUB 3,375.49; independent replay reconciled within RUB 1.46e−11). That explains the then-unavailable annualization — not executable profitability. `annual-excess.v2` above now scores those windows with the deficit-path TWR instead of a null rate; do not replace that measured rate by zero or a direct endpoint ratio, and do not relax funding/risk gates. Automatic-account evaluation adds `account_checks` (shortfall-row count, first shortfall date, minimum free cash — now also underwater episodes and the maximum virtual top-up) to period-rate tooltips; `execution-proof.v1` remains additive, but evaluation/run IDs change.

## Signed funding in mean reversion (2026-11-17)

For `perpetual_quarterly_same_asset`, `mean_reversion` joins local MOEX ISS FORTS EOD history on trade date and requires a published, verified or explicitly estimated rate for each clearing; the cash effect per clearing is `−position × SWAPRATE × near_lot × quantity`, feeding ledger P&L, equity/LQDT comparison and trade gross/net. On next-open proxies, funding counts only while the position stays open through that day's proxy clearing. The pair screener requires a local near-perpetual funding-history cache: an unresolved gap prevents the proof and missing values are never silently zero. Non-perpetual calendars receive no funding. MOEX EOD `SWAPRATE` is the exchange-published clearing result; the app never reconstructs minute-average `D` or `K1/K2` regimes, and the lot comes from the contracts intake snapshot.

### Exchange check and short gaps (2026-11-18)

- One offline resolver serves the pair catalogue, `mean_reversion`, `funding_only`, training replays and the S2 pair screener. A finite published rate, **including zero**, wins; a supplemental MOEX re-download can supply a missing number. A documented extra session without clearing has **no payment and no rate**: keep genuine candles in price replay, never add a weekend settlement to carry, never move or duplicate the next regular rate; without a same-day LQDT quote use only its last observed close and identify its date.
- For **1–3 consecutive missing clearing sessions** only, book the **same** signed `(previous + next) / 2` per underlying unit on every missing date. Resolve on the perpetual's complete local EOD history **before** selecting a quarterly or its positive-volume dates. Never bridge 4+ sessions, an unbounded edge, an unverified clearing, the 2022 FX regime change, the sample end or the training/validation boundary; no midpoint restores a missing `SETTLEPRICE`.
- Cash is attributed retrospectively under the existing position/sign/lot rules. A carry decision needs a complete prior window: a midpoint is available **after** its right-hand clearing, never for the same settlement decision. A prefix or training account that would need a later rate is unavailable, not computed with validation data. Ledger/CSV distinguish a published zero, a flat position, `rechecked`, `midpoint` (both source dates/rates) and `no_clearing`. See [historical intake](../../data/docs/historical-pair-intake.md#funding-reconciliation-2026-11-18) for live-source evidence and the read-only recheck command.

## Historical pair registry (2026-11-17)

The pair selector is asset-first, then maturity-pair (`GLDRUBF` → `GLDRUBF/GLZ6`, … `GLDRUBF/GLU3`); calendar assets occupy their own group. The registry holds 85 additional historical pairs for CNYRUBF, IMOEXF, GAZPF, SBERF, RGBIF, USDRUBF, SLVRUBF and EURRUBF; BTCUSDF has no extra maturity with ≥20 common observations. Daily ISS candles and FORTS EOD histories extend to each perpetual's first candle (dates/counts in `historical-pair-intake.md`); local datasets are ignored and not committed. `data/w1/historical-contracts.json` supplies expired-quarter terms, with tick/lot and margin falling back to the current quarterly snapshot of the same underlying and expiry proxied by the final daily candle; proof payloads identify and hash these assumptions. Thin pairs stay visible and checkable: there is no whole-window V/C pre-screen (retired by #413); executable volume is enforced per fill.

## Spread display & causal normalization (2026-11-16)

- Series carry `spread_rel` / `spread_open_rel` / `spread_last_trade_rel`: the spread as a percentage of the far leg (pair: RUB-normalized near−far over far contract value; calendar: points over points) — a pure same-row ratio with no look-ahead. Per-fill blocks carry `spread_fill_rel`; the spread pane plots the relative spread.
- The normalization select (`#norm`, spread chart only) offers raw, residual vs expanding mean, residual vs trailing rolling mean (20/60), rolling z-score (20) and residual vs trailing OLS detrend (60). Every transform is strictly causal and a visual scale only — it never feeds signals, and markers stay tied to trades.
- Table spread cells show % of far with the absolute value secondary; CSV gains `spread_rel` / `spread_open_rel` / `spread_last_trade_rel` (absolute columns kept). P&L, ledger, tiles and totals stay in RUB. `run_id` changes versus slice-3 payloads for identical selections; `execution-proof.v1` remains a strict superset — additive optional fields only.

## Reconciliation contract (asserted in tests)

- `Σ ledger.costs == Σ trade entry+exit costs` (±0.02 ₽ rounding).
- `Σ ledger.mark_pnl == Σ trade gross` (telescoping; pair-book prices are RUB-normalized `near*mv − far*mv`).
- `last(ledger.cumulative_net) == Σ trade net` (±0.02 ₽); `ledger_reconciliation_rub == 0.0`.
- `cost_totals` equals the sum of per-side component dictionaries; the broker component follows the dated VTB schedule (A-09): 0.0 through 2026-12-31, RUB 1 per contract per leg side from 2027-01-01. Same inputs → identical `run_id`.

## Global candle timeframe (2026-11-19)

The settings dialog selects a candle interval; `1d` remains the default and `/api/timeframes` is generated from `packages/core/src/moex_spread_lab/core/timeframes.py`. Add a registry entry with its ISS interval, local filename suffix, bar kind and adapter capabilities before exposing another interval; missing interval files are reported unavailable and the loader never substitutes daily data. `1h` supports price-based pair proof only — calendar proof, funding-only/carry and the batch screener stay day-only and gated. Pair timestamps are unique ISO-like local bar keys; the chart converts MOEX-local timestamps to epoch using the current Moscow UTC+03 offset and displays in `Europe/Moscow`. Each hourly bar uses the previous observed daily LQDT close; the source mark date is carried through attribution, ledger, search and sizing. Liquidity screens aggregate hourly volumes by session to preserve the minimum daily volume rule; daily SWAPRATE is not multiplied across hourly bars.

## Global execution fill (2026-11-20)

**Настройки → Исполнение** (`price_fill`, default `reference_same_bar`) is a project-wide research preference alongside capital, timeframe, split, slippage and screens. Older `research-settings.json` files receive the default on read without rewriting; funding carry keeps `same_day_settlement`. The per-panel execution selectors were removed, the timeframe `<select>` became a segmented control, the «Применён лучший из проверенных вариантов...» banner is cleared on successful Optuna runs, and backdrop-click closing complements `Esc`.

## Runtime performance contracts

Cached, native and parallel paths must return results **bit-for-bit identical** to the single-threaded reference (`MOEX_PROOF_REFERENCE_EVAL=1`, `MOEX_PROOF_DISABLE_C=1`, `MOEX_PROOF_WORKERS=1`), preserving admission, sizing, funding, cost and risk semantics, IEEE-754 arithmetic without FMA contraction, the Optuna trajectory, `rank_score`, `plateau` lamps, `canonical reason` and `run_id`. Gates: `packages/proof/tests/test_perf_equivalence.py` and `packages/proof/tests/test_fastcore_parity.py` — a change that cannot preserve them is a contract decision, not a refactor.

- **Inputs and caches.** HTTP proof routes require a validated mart generation; its reader pins typed candles, histories, contract terms, LQDT data and the RUONIA snapshot. The RUONIA source is content-hashed into the mart epoch; calendar calculations fail closed when the snapshot is absent. Input and calculation caches also cover window slices/`window_meta`, rolling z-values, prefix sums and H1 windows; `StudyWindow.full` is built once per study and `MOEX_OFFLINE_ONLY=1` blocks network re-downloads.
- **`_fastcore` (C99).** Hot numeric loops live in `packages/core/src/moex_spread_lab/core/_fastcore.c`, compiled lazily with `clang`/`cc -O3 -ffp-contract=off -shared -fPIC` under a lock and atomically swapped in; without a compiler or with `MOEX_PROOF_DISABLE_C=1` it falls back to the equivalent pure-Python implementation. It provides zero-copy `Py_buffer` primitives over `array` window columns, `compute_rolling_z`, the native calendar engines (`calendar_sample_z` double-double arithmetic, `calendar_zscore_scan`, `calendar_convergence_scan`), `clean_obj`, `mean_reversion_scan` and `size_proof_metrics` with `exact_round2` and the `scalar_only` training mode.
- **`metrics_only` pipeline.** Training trials and plateau probes skip presentation-only work (commissions, LQDT overlay, notes, `_rel_pct` series, JSON serialization, `summary` assembly) while finalizing every structural quantity the metric depends on; `size_proof` runs without `deepcopy(unit)` and builds a compact 4-field ledger.
- **`CohortWorkerPool`.** Batch work (`batch_search`, `strategy_search`, `checked_plateau`, `window_summaries`) uses a long-lived `spawn` pool: one `ProcessPoolExecutor(max_workers=1)` per slot, activated with ≥3 valid windows and ≥1500 bars (or `MOEX_PROOF_FORCE_POOL=1`), bounded by `MOEX_PROOF_WORKERS`. Windows are LPT-assigned using current selected-source sizes, ordered canonically per shard; `StudyWindow` instances are built once per worker and kept in `_WORKER_COHORTS`. Evaluation uses adaptive one-jump fan-out with a two-phase Canary + fan-out on failure that guarantees the canonical minimum-index rejection reason; cancellation is polled cooperatively (`POLL_INTERVAL_SECONDS = 0.05`) with cohort release in `finally`. Monkeypatched test components fall back to the single-process path.
- **Bootstrap and streaming.** `/api/bootstrap` returns settings, strategies, catalog, coverage and the verified mart epoch together. Proof requests carrying an epoch are rejected on mismatch; the browser uses this guard and drops window readings when the mart generation changes. The browser requests `/api/proof/run` without plateau, renders its result immediately, and requests single-window `/api/proof/plateau` asynchronously. Epoch, settings and request-identity guards prevent late responses from replacing the current view; stale requests are cancelled via `AbortController`. Legacy streamed runs with `include_plateau=true` still emit a `primary` frame before the final report. Ordinary JSON remains supported.

## Registered funding-carry strategies

A distinct pair-only, daily strategy may opt into `carry_settlement_intents.v1` with `same_day_settlement` and a non-empty, entirely tunable numeric schema. The proof boundary validates event chronology, pair/volume/expiry and assignment constraints and independently computes funding, settlement cash flows, fees, benchmark and sizing from evidence; plugin-supplied money is discarded. Forced terminal marks are not executable exits, and normal exits lose exit-day funding. Installed code is trusted: strategy conformance and causal-truncation tests remain mandatory. See `packages/strategies/docs/carry-intent-boundary.md`.

### Automatic search starting constants and reproducibility

Automatic optimization uses `search_start_parameters` from immutable research
settings, keyed by strategy id. Missing entries/axes use the registered base-schema
constant defaults (also displayed in Settings), not editor or per-window drafts. The current editor values are ignored, valid or invalid;
manual simulation still uses and strictly validates them. Each family gets its
own configured starting point; no editor-to-family translation is used for it.
The active strategy still provides the existing family tie preference.

`optuna_trials` is a positive integer (default 80, maximum 10000), **per prepared
strategy**; the enqueued starting point consumes one trial. It applies to both
single-window and cohort optimization. Search metadata carries the budget and
configured constants. Manual financial identities and the persistent cache keys
of the deterministic run/plateau/window routes exclude these search-only
controls, so editing them keeps those cached results; the cache key does record
whether the compiled `_fastcore` kernel was active. Offline UI-smoke bounds may reduce the test budget
only; production settings are never overridden by that test hook.

Fixed nonzero seed, data, registry, settings, family selection and budget replay
the same search, independently of editor parameter changes. Seed 0 intentionally
chooses a fresh run seed. Foreign/malformed parameter maps, unknown strategies,
invalid settings and execution/sizing options still reject. No funding, capital,
liquidity or source-data checks are relaxed.

### Inspecting non-optimizable windows

`/api/proof/context` returns only locally available raw leg prices, catalog
coverage and read errors. It never returns simulated trades, account paths or
returns (`financial_result: null`). The UI can open rows without optimization
checkboxes and displays this separate inspection view. Missing legs stay missing;
there is no network acquisition, interpolation, synthetic funding or cross-window
result retention. Requests use the normal mart epoch guard and late responses are
ignored after navigation.

Leg points are raw contract quotes in the same units as the proof leg charts
(calendar rows use `near_price`/`far_price`, never the lot-scaled ruble
`*_close` notionals). A pair window ends at the far expiry, the calculation end
or the price-coverage end; when none is known, every leg stops at the earliest
last bar of any leg, so an expired dated partner never lets the perpetual leg
plot post-expiry history. The ruble sign is shown only for ruble-quoted legs:
IMOEXF/RGBIF quote index points and BTCUSDF quotes US dollars.

Pair catalog `price_coverage` counts the intersection of local raw candle timestamps;
`calculation_coverage` counts the funding-policy-supported intersection. Neither
is an exchange lifetime calendar. For CNYRUBF/CRZ2, the observed Mac daily inputs
contain 128 CRZ2 candles (2022-06-20–2022-12-15), but only 9 supported paired
calculation dates (2022-12-05–2022-12-15). Earlier prices remain inspectable;
unsupported pre-December funding remains unsupported. The user CSV from the
exchange has 64 rows, starts 2022-09-16 and ends 2022-12-15 and is not evidence that funding
for the perpetual leg is available before the support boundary.
