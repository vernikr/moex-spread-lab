# Decision register

Updated 2026-12-10. User answers override proposed interpretations; project assumptions and delegated defaults remain distinct from verified external facts.

| ID | Confirmed user decision | Boundary / unresolved part |
|---|---|---|
| A-01 | Initial test operates on the same account as LQDT. | No legal/operational ring-fence inferred; collateral and broker recourse unverified. |
| A-02 | Exceeding the planned RUB 30,000 requires explicit user approval. | The delegated default permits proposals for at most 15,000 additional gross funding over the whole pilot, for existing-position liquidity/de-risking only. Each use still needs explicit approval. Emergency availability and delegated ceiling selection are not approval to transfer money. |
| A-03 | Use one realistic virtual portfolio. Attempt all eligible signals without discretionary omission; record constraints and reasons for nonexecution. | No fictional fills when price, capital, tradability or validity prevents execution. No second unconstrained portfolio requested. |
| A-04 | Acceptable final **underperformance versus LQDT** over several months: **RUB 10,000–15,000**. Emergency top-ups are possible. | The user resolved the numeric wording and then the benchmark-relative loss basis. Delegated risk defaults below specify action rules; per-idea/aggregate stress calibration and tax basis remain unverified. |
| A-05 | For this private, single-user pet project, treat freely accessible public market data as available for the project's local research, storage and calculations; do not block the research pipeline on unresolved ISS-use terms. If better historical contract evidence is unavailable, use the current contract parameters as an explicitly labelled fallback assumption. | This is a project operating assumption, not a legal opinion or proof of MOEX permission. It does not create redistribution, public-service, broker, live-trading or unattended-runtime authorization. Historical executable bid/ask is excluded under A-08. |
| A-06 | For medium-term analytical research, treat the close of an ISS candle (1m/10m/1h/1d) as the project's working price proxy for an available market price at that interval. Use the proxy with delay and cost sensitivity; do not present it as a reconstructed historical bid/ask or guaranteed fill. | This is a modelling assumption for exploratory analysis. It does not resolve intrabar order sequence, two-leg synchronization, queue position, partial fills or execution price uncertainty. |
| A-07 | Use the inspected reference methodology for a two-layer LQDT benchmark: observed `VTBM → LQDT` and an explicitly labelled extended proxy `CBR_RUONIA → FXMM → RUSFAR → VTBM → LQDT`, stitched by returns after VTBM split correction. | Proxy periods are not actual LQDT prices and cannot replace the observed benchmark for a clean account-level conclusion. Missing proxy source rows remain missing; no rate or price is invented. |
| A-08 | Historical order-book, bid/ask and actual-fill data will not become available in this project. Continue with candle closes as labelled analytical price proxies. For the user's medium-term manual reaction, the close-to-book difference is treated as secondary to reaction delay and covered by delay/cost sensitivity. | The project does not claim reconstructed fills, queue position, two-leg simultaneity or guaranteed prices. This is no longer an offline-research blocker; live execution evidence remains a separate gate. |
| A-09 | The user's current VTB tariff is `Профессиональный` (confirmed 2026-12-04, `docs/inputs/professionalny.pdf`; it replaced `Мой Онлайн Прайм`, evidenced 2026-11-03). VTB broker commission for derivatives is zero through 2026-12-31 inclusive under both, and **RUB 1 per contract from 2027-01-01** under VTB Appendix 9 (version of 2026-07-31, item 3.2; `docs/inputs/vtb_appendix9_2026-07-31.pdf`, #472). `tariff_profile()` carries this as a dated `broker_fee_schedule`; exchange fees remain instrument-dependent. | The PDFs do not establish margin, collateral eligibility, KPUR treatment, liquidation rules or whether optional Advisory services are connected. Appendix 9 can change again; a newer version needs a new dated segment. Item 3.2 excludes some legacy/special plans, not No. 60 `Профессиональный`. |
| A-10 | The user confirms that the VTB account uses EBS and that KPUR is assigned. Use these as account facts in the working risk profile. | The exact EBS perimeter, current LQDT treatment, individual coefficients and current client display remain unverified; the profile must use labelled approximations and must not treat core LQDT as pilot cash. |
| A-11 | Comparison rule (2026-11-08): the benchmark portfolio holds the whole allocation in LQDT. The studied portfolio may use the allocation freely: any futures size the user chooses and the broker allows, with all remaining cash held in LQDT. | Replaces the stand-alone 1-contract/idle-cash accounting for new runs; existing S1–S2 numbers use the old accounting until reimplemented. Margin cash is assumed not to earn LQDT unless collateral eligibility is evidenced; position size, margin limits and variation-margin funding from LQDT must be explicit parameters. |
| A-12 | Execution and cost rules (2026-11-08): the user's reaction time (3 min–1.5 h, brief) rules out day-long delays, so daily research fills at the next open (or uses a shorter timeframe). LQDT is not used as collateral because the charge consumes its yield. Costs are the published exchange tariff plus slippage as a parameter; the per-leg-day funding charge is removed. Volume is not a strategy input: a pair is either tradable on every day of its window or excluded. | The 100-contracts-per-leg-per-day threshold is an assistant-selected working value (`MIN_DAILY_VOLUME`). Tariff group assignment for metals, RGBI and BTC is an assumption. Open prices of thin legs may be noisy; fills remain proxies, not bid/ask evidence (A-08). **Replaced (#658, 2026-12-12):** the 100-contracts-per-leg-per-day threshold and the statement that volume is not a strategy input no longer apply. Calendar entries are capped at `entry_volume_cap_percent` of the fill bar's volume through the shared `size_proof`, the same rule as pairs; the threshold itself is removed. The calendar has no fixed-quantity mode: the accounting unit is one spread and `size_proof` sets each trade's own count. |
| A-13 | Calendar spreads are traded through the exchange's native calendar-spread instrument (2026-11-08). | Verified: ISS serves its history; tariff is the sum of both legs, margin is as for two legs, slippage is paid once. Native spreads are liquid only in their front window, so the volume rule applies to the spread's own volume over that window (assistant definition). |
| A-14 | The execution-proof screen uses **Lightweight Charts 5.4.0 (Apache-2.0), vendored same-origin** (`vendor/lightweight-charts.standalone.production.js`), never a CDN, rendered as a single multi-pane `IChartApi` instance (#597); `execution-proof.v1` is a strict **superset** of `calendar-proof.v1`. A missing `universe` in a request defaults to `calendar_native`. Accepted by the user's Slice 1/Slice 2 approvals (2026-11-16) and upgraded to 5.4.0 (2026-12-10). | Vendored dependency pinned at 5.4.0; upgrades are explicit PRs/commits with the license notice refreshed. Pair spreads remain RUB-normalized proxies, not native instruments. Calendar `run_id` values change because `universe` is now hashed (accepted). Prices stay candle/settlement proxies (A-05/A-06/A-08/A-11/A-12); no broker connection or executable-fill semantics. Deep links carry only `universe`/`pair`/`asset`/`strategy`. |
| A-15 | Support **only CPython ≥3.15** (2026-12-03, workstream #448 via #503): every manifest's `requires-python` moves from `>=3.12` to `>=3.15`, `.python-version` pins 3.15.2, basedpyright types against 3.15, and CI drops the second-interpreter `py-compat` leg (#503). The data-archive code migrates from the `zstandard` package to stdlib `compression.zstd` (PEP 784), keeping level 19 and frame checksums; unused `duckdb` is removed (#494 closed); `pyyaml` goes 6.0.3 → 6.0.4 for its cp315 wheels. | Supersedes #495's "keep the 3.12 pin / test oldest + newest" AC. **Deferred:** `complexipy` stays 5.6.1 — its linux cp315 wheel already exists, while 9.x rescoring would move every `code_health_gate.py` ratchet (its own migration). `runtime_signature()` loses the duckdb entry: the derived-proof cache key rotates once (one-time recompute); bench `run_sha` and product output hashes observed unchanged on Mac at 2b9751e. |
| A-16 | Rejected **HTTPX** as the ISS pagination transport (2026-12-03, workstream #448 via #498): the reusable sync `httpx.Client` pilot preserves the injected-opener contract (timeouts, retry classification via `OSError` mapping, pacing, decode path shared) but does not stay. | Deterministic local workload (80 pages × 100 rows, HTTP/1.1 keep-alive server with `TCP_NODELAY`, 3 trials per leg, page digests identical across all 12 runs): plain urllib 0.106 s vs httpx 0.116 s (httpx ~9% slower); TLS urllib 0.265 s (80 handshakes) vs httpx 0.119 s (1 pooled connection) — 2.2× on transport only. Production paces ≥0.1 s/page (`ISS_DELAY_S`), so the best-case saving of ≈0.15 s per 80 pages is ≈1.8% of refresh wall time (transport noise); httpx additionally costs +12.4 MB peak RSS and a 1.82 MB / 6-package disk closure, and the pilot adds shim code without reducing the 558-line transport. Tenacity stays out. |

## Product direction (confirmed 2026-11-08, revised 2026-11-18/20)

The user prioritizes a private research screener over a signal-first workflow: select a futures pair, strategy and parameters, inspect the strategy and matched-LQDT wealth curves and return/risk measures, and search parameters for a chosen pair or basket of pairs. The saved `СКРИНЕР_epub.md` is a detailed product hypothesis, not evidence of an existing product or validated trading rules.

The proof workbench supersedes the S2 pair table at `/`: library-based auto-tuning per selected strategy, per-field plateau lamps and a fresh proof on every search. It does **not** override A-03's single shared-capital virtual portfolio, the research/live boundary, or any trading authority. Key product boundaries: a table-first interface (each row a pair with source context, trade count, annualized performance versus LQDT and percentage risk, never absolute RUB metrics; one strategy and its parameters apply to all pairs; row checkboxes select pairs for automatic search of a stable parameter plateau); honest later-period validation rather than a best historical curve; a zero-trade or inconclusive result is valid. The original brief remains the source record; current priorities are in Stages 4–8.

**All UI/parameter controls are research-hypothesis changes only.** They never alter A-02/A-04, the pilot's fixed RUB 5k buffers / 10k risk trigger / 15k shortfall boundary, emergency-money rules, broker authority, or any claim about executable returns. Current settings, scores and diagnostic limits are in [`packages/proof/docs/execution-proof.md`](../packages/proof/docs/execution-proof.md); product direction is tracked in the [Issue #12](https://github.com/vernikr/moex-spread-lab/issues/12) workstream.

## Implementation decisions (2026-11-26 – 2026-11-28)

- **Obsolete data-availability cleanup (#383, workstream #378).** Removed duplicate `_offline_only` definition in `pair_screener/inputs.py` (consolidated onto `pair_data._offline_only`), removed dead `ScreenerInputs.history` property (only caller `web/server.py` now writes directly to `data/analytics/proof-searches.jsonl`), removed duplicated calendar H1 path selection in `calendar/h1_candles.py` and `calendar/data_cache.py` (replaced by `resolve_h1_source`), and removed unreachable frontend fallback strings (`'нет локальных данных'`, `p.status.replaceAll('_', ' ')`) replaced by `data-reasons.js`. Invariants are guarded by `packages/strategies/tests/test_cleanup_invariants.py`.

- **Refresh readiness and final validation (#387–#389).** Resume checks retained-file presence, not every candle again; the complete collected generation crosses a unique-file integrity/coverage barrier before atomic publication. Corrupt entries are invalidated for the next explicit retry. Exact contract terms use the same positive financial-field validator as proof and are co-published with candles; absent expired-contract specifications block readiness rather than inherit another contract's parameters. Candle coverage and missing specifications are separate diagnostics. Settings load state is explicit, completion metadata is re-synchronized, and startup waits name pending requests without synthetic percentages; optional coverage does not block catalog interaction.

- **Ordinary mutable H1 inputs (#380, #385).** `resolve_h1_source(root, secid)` is the single offline resolver shared by screener, calendar and intake: `candles-screen` → `candles` → `candles/1h`. H1 uses the same JSON inputs and verified Parquet mirrors as other timeframes, without a separate activation/read/write policy. Historical sources recovered from archived Parquet must retain identical normalized rows, source-page provenance, metadata and price semantics; regenerated JSON receives its actual SHA-256. Global refresh remains strictly all-or-nothing, with ordinary hash and row verification.

- **Test-fixture ownership (#369).** Strategy-only helpers live with strategy tests; shared synthetic workspace builders live under root `tests/` and are imported by proof and browser fixtures rather than by importing test modules. No production or data contract changed.

- **Remote workspace ownership (#362).** Workstation bridge and isolated benchmark tooling live in `packages/remote`, depend on `core`, and retain the `moex_spread_lab.remote` import path. The root application retains the CLI composition and namespace initializer.

- **Completed ISS history has no age-based expiry (#332).** The user replaced #284's conservative 24-hour limit: a closed range captured after its Moscow end date is reusable without a time limit, subject to page and pagination validation. Open ranges, unknown or future capture times remain ineligible. Historical corrections are possible, so reconciliation is explicit, not automatic; raw-body retention is unchanged.

- **Retired W1–W7 research pipeline and sealed W7 validation (#190).** Stage-9 accounting is costs, VTB account risk, causal sizing and the portfolio overlay; `import moex_spread_lab.accounting` no longer loads research/validation/replay/ledger/Parquet code. No change to proof/screener validation shares, costs, capital controls or trading authority.
- **Retired S2 compatibility surface / maximum-reduction policy (#243).** The S2 API (`/api/run|screen|optimize|catalog|runs|searches`, `proof.screener_search`, `proof.web_legacy`, `moex_spread_lab.screener_search`) and the `research`/`validation` root shims were deleted. Standing policy: delete unused code/routes/shims instead of preserving them, with behavioural tests (incl. negative) and a register entry. Retained: `strategies.pair_screener`, `/api/proof/*`, settings/timeframes/dev routes.
- **Calendar dead-code removal / no fabricated margin rows (#232).** Removed unreachable `proof_runner` branches and the fabricated zero-margin cross-expiry/synthetic-triangle rows emitted by `catalog_builder`; missing safety-critical margin data must never become zero cost. Proof/accounting/capital contracts unchanged.
- **Pair-strategy consolidation (#234).** Consolidated the P7.2 mean-reversion and pair-screener shards into their owning modules; `screen_pairs` retired in favor of the proof workbench; pair input caches use bounded LRU `HashedJSONCache`; `signal_day` follows positive-volume rows. No pricing/accounting/strategy rules changed.
- **Retired S3 reference loader & dead strategy-registry exports (#231).** Deleted the obsolete S3 reference loader, its CLI/manifest entries and root shim; `StrategyRegistry.for_universe/items` removed (`.as_dict` kept); `strategies/signals.py` simplified without changing strategy math, fills, levels or `run_id` parity. Negative tests verify the retired pieces stay absent.
- **Retired server-instance discovery record and dead CLI aliases (#210).** The loopback server no longer writes/removes `data/analytics/server-instance.json`; unreferenced CLI aliases deleted. Retained `/api/proof/*`, settings/timeframes/dev routes, `strategies.pair_screener`.
- **Retired `funding_screen` / consolidated `funding_carry` engine (#233).** Deleted the unreferenced `funding_carry.funding_screen` one-off; collapsed the P7.2 carry-strategy shards into `engine.py`; fixed `parameters.exit_conditions` to interpolate `warmup_observations`. Retained `HashedJSONCache` LQDT caching and `build_carry_strategy`/`replay_carry_intents` parity.
- **Single-pass architecture DAG suite (#203).** `test_architecture_dag.py` parses each file once into a shared `(source, AST)` cache; cycle detection reports DFS paths; every owned function at cognitive complexity ≤15, so the five Ruff `PLR0912` per-file ignores were retired. No production/layer/gate change.
- **Strategies CLI cut & deduplicated pair loaders (#237).** Deleted the pre-Stage-9 study/screen subcommands and `cli_parsers.py`; `strategies/cli.py` registers only `calendar-study` and `screener-run`. `analytical-baseline.v1` contract unchanged (produced by the scheduler baseline); pair data math moved to shared `strategies/pair_data.py`. `packages/strategies` now has zero `complexipy > 15`.
- **Lake dead-surface retirement & typing-ceremony removal (#245).** Deleted `ParquetBarStore.read_bars`, `RawResponseArchive.pin` and the `BarStore` protocol; collapsed self-referential/typing-ceremony classes to concrete types; `catalog_path` gone. No payload/CLI/import-path change; `packages/data` ≈ −28% tokens.
- **Retired W1–W7 pair audit and proof runtime alias (#219).** Removed the 12-pair offline audit, `audit-pairs` CLI, root audit shim and `proof_runtime` alias; the manifest no longer advertises `offline_pair_audit`; negative import tests keep them absent. Active proof/cohort/accounting contracts unchanged.
- **Memoised side-cost contract parse (#220).** `payload_tools.load_contracts_for_side_cost` memoises the successful parse of `current-intake.json` + `historical-contracts.json` on file identity (bounded `HashedJSONCache`); a missing/corrupt contracts file still raises and must never degrade into an empty mapping, which would silently price side cost as zero. Warm path ≈30×.
- **Proof worker/window shard consolidation (#222).** Deleted the single-caller `pool_reports` facade and `worker_window` shard; collapsed the duplicated window-summary loop; replaced module-passing ceremony with direct imports. No public entrypoint change; proof/cohort/accounting behaviour and the canonical replay pipeline unchanged.
- **Per-leg multipliers in fixed pair risk accounting (#224).** The sub-kopeck account curve uses `(near_mult, far_mult)` matching trade P&L/ledger; the redundant `size_daily_pair_plugin` facade retired; intent span/signal validation stays in `strategies.base`/`pair_screener.intents`; funding row fields remain part of the replay/bridge payload contract.

## Delegated operational defaults (not empirical findings)

The user delegated interim drawdown and maximum top-up defaults and approved moving to Stage 2. The [versioned pilot policy](risk/pilot-policy.md) owns these provisional numbers, their review and reporting conventions, and the conditions for resuming.

No user approval of a strategy, stack, legal interpretation, automated trading permission or VPS deployment is implied by these decisions.

## Temporary pair margin assumption (#391 / #392)

The owner selected `constant_10pct_larger_leg`: pair GO is 10% of the larger absolute RUB leg notional, including each leg's quantity and RUB price-point multiplier. The rate, not the RUB amount, is constant. It is the only Settings method until evidenced alternatives are implemented. Entry sizing uses fill-time inputs; holding requirements use the applicable observed marks, preserving journal-only row conventions. Standalone historical GO is not needed by this method, but missing lot/tick economics must still fail closed. This is not verified MOEX/VTB EBS/KPUR margin or netting, does not remove VM/capital buffers, and grants no funding/trading authority.

Verification for #392 re-records the mixed-cohort numerical/run-ID goldens because the approved margin assumption intentionally changes affordable quantities, daily posted cash and method metadata. Fixture digests now include explicit settlement references; stress-screen fixtures scale tick economics instead of obsolete standalone GO. Fast/reference byte parity remains enforced (identical unit-margin arithmetic before quantity scaling). At that checkpoint browser cohort-lamp scenarios enforced the stress reserve (retired later by #413 below): a deliberately unbuffered maximum-size replay can legitimately suffer a cash shortfall and must remain unranked, not receive an invented score. Historical lot/tick economics remain a separate unresolved #390 dependency.

## Contract description and tick fallback (#393)

Manual global refresh resolves missing contracts from the exact SECID's ISS description first (lot, quote unit and dates). Exact contract tick size takes priority; when absent, a non-expired current contract with matching asset code and lot size may donate only tick size. The donor SECID, retrieval provenance and assumption are retained and surfaced in refresh diagnostics. RUB-per-one-unit quotes derive the RUB point multiplier from the target lot; unsupported quote semantics cannot borrow a donor tick value. Current description retrieval is not a historical as-of specification. The configured constant margin is mandatory, never an optional exchange-GO fallback. All-or-nothing publication remains unchanged.

## Explicit valuation marks, not contract snapshot prices (#394)

Contract economics and valuation marks are separate inputs. Pair catalog stress gates use the maximum shared-method margin over synchronized closes inside the registry window, clipped by any `through` cutoff. This is an ex-post window diagnostic, never an entry-size reference. Missing marks/economics remain unknown; current settlement is neither a prerequisite nor a fallback. Account-risk assessments require explicit reference prices at the API boundary; the standalone CLI deliberately selects first-study marks when a study is supplied and snapshot marks only for its current-snapshot mode. This removes the implicit snapshot fallback from historical consumers.

## Retire the fingerprinted file-sprawl cache (#400)

The filesystem fingerprint and `data/analytics/derived-cache/` storage are retired: their freshness check repeatedly walked mutable inputs and source trees. Mart catalogs use a materialized artifact keyed by the verified mart and calculation digests; non-mart fixture catalogs are built without this cache. Canonical hashing, the hashed-JSON LRU and request-local telemetry remain unchanged. HTTP proof and catalog calls require a verified mart so a missing or corrupt generation cannot silently fall back; non-HTTP compatibility still permits legacy reads. RUONIA is snapshotted in the mart and its source hash contributes to the epoch; calendar calculations fail closed when the snapshot is absent.

## Funding eligibility is independent of turnover (#412)

A perpetual funding payment belongs to the position held at the applicable clearing, not to new trades or either leg's turnover. Coverage includes every perpetual candle/history session **inside the potential pair calculation span**: overlapping candle bounds for price strategies, overlapping history bounds for settlement-based carry. Interior zero-turnover or absent far-leg observations cannot shorten that sequence. Unrelated dates before a quarterly contract's input history begins or after it ends are not requirements for that pair. The full perpetual timeline is resolved independently, before selecting the far contract.

Missing required settlement marks fail closed in both carry admission and direct evidence resolution. Explicit zero, unresolved rate and evidenced no-clearing sessions remain distinct. Existing daily replay retains position-at-clearing timing, direction and lot/quantity scaling. This does not introduce intraday funding, fabricate a clearing on every calendar date, or turn an unpublished rate into zero. Retrospective midpoint estimates retain explicit provenance and the historical-regime boundary; they are a research policy, not a MOEX rate-determination rule.

Authoritative source boundaries:
- [MOEX March 2022 currency methodology](https://fs.moex.com/f/16447/perpetual-futures.pdf), pp. 2–4: intraday/EOD distinction, EOD swap-points component, direction and contract-lot scaling. Its TODTOM-specific fallback is not a blanket missing-ISS-rate policy.
- [MOEX effective-date notice](https://www.moex.com/n52418): from **2022-12-05**, currency EOD VM replaces the old swap-points component with stabilizing funding. Do not interpolate across this boundary or reconstruct the older regime using current parameters.
- [MOEX April 2026 guide](https://fs.moex.com/f/22748/faq-vechnye-fjuchersy-20082025.pdf), pp. 6 and 14: position size/direction at clearing, zero funding, and funding × lot in VM. A position closed before clearing does not pay/receive that event's funding.
- [MOEX unified-session notice](https://www.moex.com/ru/derivatives/unified-trading-session): from **2026-03-23**, mark-to-market clearing moves to 23:50–00:30 with settlement on T+1. Current wall-clock times must not be projected onto earlier history. Daily replay is a session-level research model, not an audited intraday clearing/T+1 cash-settlement adapter; applying a daily rate to every hourly bar remains rejected.

Published historical SWAPRATE and effective contract units are inputs, not rates recomputed from today's formula or limits. Exceptional no-clearing dates require explicit evidence; a working Saturday is not an additional weekend session. The [daily funding contract](research/funding-clearing.md) records source units, supported instrument groups, historical boundaries, session distinctions and model limits. Further effective-dated contract/calendar and real-account settlement validation is tracked in #412; these references do not claim that every supported historical event has been audited.

## Retire window pre-screening (#413)

Pair and calendar catalogs describe input/proof availability, not whole-window volume or capital suitability. The preliminary V/C producers, extrema scans, verdicts, admission gates, waiver controls, risk reports and UI badges are retired, not replaced by permissive placeholders. This supersedes A-12's historical whole-window volume exclusion and the retired stress-buffer assumptions; it does not assert executable liquidity or unlimited funds.

- **Preserved:** source volumes; required observations, settlement prices and funding evidence; per-observation/per-fill execution rules; actual margin, positions, cash, P&L, costs, shortfall diagnostics and reconciliation. Bar volume is the causal entry-volume reference (see the #658 note on A-12), not a window verdict. Paired observation existence is not a minimum-volume reduction.
- **Sizing:** Python and C99 maximum-affordable sizing use posted margin plus entry and entry-priced exit-cost reserve. The retired 3× stress multiplier and VM/uncertainty reserves are removed. Existing initial-capital and finite-funds checks remain. The independent EBS undercoverage charge helper remains separate from the deleted stress API/CLI.
- **Stored contracts:** windows-catalog v6 rejects older screening artifacts, including the v5 top-level volume threshold. Calendar-study v3, max-affordable sizing v3, accounting manifest v2 and carry-strategy v2 identify the changed contracts. `research-settings.v2` omits both waiver preferences; unmarked/v1 stored settings migrate read-only and are cleaned on the next valid save. New writes/overrides reject retired keys. Persistent proof entries are invalidated by the calculation-code digest; report identities include the changed evaluation envelope.

The future contemporaneous capital/negative-limit model and new intelligent execution checks are not implemented by this retirement. Funding correctness is tracked independently in #412; performance targets remain in #400.


## Bounded calendar history reads (#400)

Offline calendar EOD loading pins one verified Data Mart generation for the synchronous history batch under the shared dataset/publication lock. Per-page URL/eligibility, pagination, missing-data and provenance checks remain unchanged; the generation is revalidated for every new batch. This removes repeated generation-signature/index acquisition for each contract, not integrity checks. The batch reader cannot escape its context or cross threads. Publication may wait for this bounded read to finish; no lock is held across catalog simulation or optimization. Standalone history reads and legacy/offline fallback retain their existing behavior.

### Hourly source resolution within a verified generation (#400)

`MartReader.resolve_h1` owns the unchanged screen/daily-folder/hourly-folder source precedence and diagnostics. The general market store delegates to it; calendar H1 decoding uses its already verified reader rather than reacquiring a potentially different generation just to resolve the source path. Missing H1 series are cached by mart digest alongside successful reads, but every call still revalidates the active generation first. A new generation invalidates both positive and negative entries; invalid/corrupt marts are not masked by a cached absence. The existing `allow_fetch`-dependent missing-source diagnostic remains unchanged. Legacy source resolution and network policy are unchanged.

## Shared hourly row keys (#400)

Hourly window rows use a precompiled immutable key tuple rather than splitting the same schema string for every observation. `row_dict` accepts this tuple as well as its existing string form and preserves insertion order and strict key/value length validation. Row dictionaries remain independent, but their schema key strings are shared. This removes repeated schema parsing and key-string allocation without caching market data, changing row values or altering causal execution/funding rules.

## Window-local daily context for H1 rows (#400)

Hourly window construction resolves prior-day FX, RUONIA, benchmark date and days-to-expiry once per accepted trading day within that window. Same-day or future observations remain excluded by the existing strict-before lookups. There is no global/cross-window market-data cache. Prices, spread/deviation/margin calculations, open-quote availability, bar volumes and causal cumulative liquidity still advance per bar. Missing prior FX or benchmark evidence still skips the row before liquidity state advances; absent RUONIA retains its existing unknown-deviation semantics.

## H1 catalog metadata without retained full rows (#400)

Calendar catalogs use a metadata-only hourly preparation result, separate from the full-window cache used for proof and simulation. Both paths evaluate the same canonical per-bar values and validations, including causal liquidity, FX/benchmark coverage and margin arithmetic. The catalog path discards those transient values instead of allocating and retaining the 39-field row dictionaries; it retains only accepted timestamps to derive identical bounds, observation/session counts and source-selection metadata. Metadata results omit `rows` entirely and cannot satisfy a full-window request. Full rows are prepared when a window is requested. Existing generation/source signatures invalidate both cache forms; persisted catalog/proof envelopes and numerical identities are unchanged.

## Reversible free-cash gating and deficit-path annualization (#414)

Sizing `max-affordable.v4` and evaluation `annual-excess.v2` keep every affordability and evidence rule while changing two research-account behaviours. The negative-free-cash entry pause is reversible: entries resume when free cash recovers above zero, and held positions ride through deficits to their exits instead of being force-closed. Shortfall windows are annualized with a stepwise exact-cover TWR that repays cash deficits from future wealth up to the active margin floor — never beyond it — and subtracts the matched virtual top-up hurdle, replacing the retired null rate with a finite descriptive `п.п./г` figure. The default-collapsed Free Capital pane and one shared `account_checks` wording surface the same underwater diagnostics in the window table, period result and chart tooltip.

- **Measuring device, not money:** the virtual top-up hurdle exists only inside the research replay to measure how much virtual coverage a deficit path needed. It never injects funds, never authorizes a transfer (A-02) and never relaxes the A-04 loss basis, the pilot's fixed 5k/10k/15k boundaries, emergency-money rules or broker authority. Entry sizing still passes with zero emergency funding, using only the original envelope.
- **Preserved:** per-fill execution and cost rules, funding evidence, the initial-capital ceiling and finite-funds checks, shortfall invalidation of scoring admissibility (a finite TWR rate is a descriptive annualization of a deficit path, not a profitability claim), ledger reconciliation, and the run/evaluation identity changes recorded by the `max-affordable.v4` / `annual-excess.v2` policy versions.
- **Not implied:** no executable-return claim, no market-liquidity guarantee, no automatic or delegated funding pathway, and no change to the contemporaneous capital/negative-limit model still tracked separately.

## Unbridgeable funding gaps are unavailable in the picker (#505)

A pair window whose SWAPRATE history has a gap the midpoint rule cannot bridge (more than `MAX_GAP` consecutive sessions, a missing endpoint, an unconfirmed clearing day or a regime change) is reported by the catalog as unavailable for every strategy, with the gap as the per-strategy reason. The picker therefore never offers it: its checkbox is absent, the branch integral sweeps only available windows (#500), and the window row shows the gap reason. The proof service still excludes such a window when an API caller names it explicitly (`selection_requires_confirmation`), as defence in depth. No funding rate is estimated beyond the documented 1–3 session midpoint rule.

## One cognitive-complexity metric; `packages/data` token plan (#488)

- **Metric.** `scripts/code_inspect.py check|outline` scores functions with complexipy cognitive complexity, the same tool, naming (`function`, `Class::method`, nested functions folded into their parent) and `max_cognitive_complexity` ceiling as `scripts/code_health_gate.py`. The earlier McCabe count failed 26 files the gate accepts under `--strict-limits`, and missed deeply nested functions the gate rejects. Both scripts find gate tools on `PATH` or next to the running interpreter, so an unactivated `.venv/bin/python` works. complexipy stays bounded to `>=4.0,<6` in `pyproject.toml`, because a new major version may change the scores.
- **`packages/data` tokens.** The package-token signal is an advisory, not a ratchet. The recorded `packages/data` total (`69629`, measured after #245) is **not raised**. The current total is about 146.6k tokens: about 85.8k in `src` (`lake` 50.5k, `iss` 13.0k, `retention` 11.5k) and about 60.8k in `tests`. Decomposition plan, in priority order:
  - Split `tests/test_iss.py` (9.3k of the 9.5k test hard ceiling) by concern before it grows further.
  - Retire `lake/legacy_series.py` (the `iss-candles.v1` compatibility reader) once no staged or mart input still needs v1 JSON.
  - Merge the shared scanning code in `retention/{data_inventory,data_archive_candidates,data_retention}.py`.
  - New `data` features should offset their growth with deletions in the same change.

## Static threshold distributions for multivariate TPE (#478)

Optuna 5.1's multivariate TPE (the inherited default since #450) only models a parameter jointly if its distribution is the same in every trial. The old per-trial `exit_z` upper bound (`entry_z - step`) pushed `exit_z` back to independent sampling. `proof_kernel._search_space` now fixes every distribution before the study runs:
- `entry_z` starts one step above the lowest `exit_z`.
- `exit_z` covers `[exit.low, min(exit.high, entry_high - step)]`.
- `_suggest_point` moves a drawn `exit_z` that is not below `entry_z` down to `entry_z - step`.

The initial point is enqueued only when it lies on these effective (shifted, static) grids. Before this change, a seed below the shifted `entry_z` floor triggered an out-of-range warning and could crash. Search proposals change, so both cohort golden digests were re-recorded. In the mixed cohort, the winner moves from `12/1.0/0.4` to `11/1.1/0.4` and the best rank score rises from about 8775 to about 9632. Accounting, `run_id` composition and Python/C equivalence are unaffected. The projection puts extra probability mass on the `exit_z = entry_z - step` boundary (16 of 40 mixed-cohort trials). That is the documented trade-off for a fully joint model.

## Single writer into `data/w1` (#462)

Under the reduction policy, the `data-refresh` CLI, `lake/data_refresh.py`, `lake/refresh_merge.py` and `ParquetBarStore.upsert_legacy` are deleted. They rewrote `data/w1/candles` in place, without `dataset_lock` or receipts, and nothing in the product still called them; the UI global refresh replaced them. The runtime H1 reader (`strategies/calendar/h1_candles.py`) no longer downloads from ISS or writes into `data/w1/candles/1h`. A missing series is reported with the same reason codes as before. `mart_builder._candle_paths` now keeps one file per `{secid}_{timeframe}` in reader precedence (`candles-screen` → `candles` → `candles/1h`), because shadowed copies cannot be reached through any reader. The selected sources, and therefore the payloads, are unchanged. Only the mart's `candle_series` inventory gets smaller.

## Run-scoped digest memo and hard-linked generations (#466)

A global refresh used to hash and read the same files several times. The staging baseline, the start and end source fingerprints of the candidate mart, the reuse check and the inputs manifest each re-read every file, and a perpetual leg such as `CNYRUBF_1d.json` was parsed and proven once per pair. The outputs are unchanged; only repeated work is removed:
- **`FileDigests`** (`lake/mart_sources.py`) is a SHA-256 memo created once per refresh (or per `publish_inputs` / `build_mart` call). It is keyed by `(st_dev, st_ino, st_size, st_mtime_ns, st_ctime_ns)`. Any write, replace, re-link or `touch` changes the inode or ctime, which user tools cannot restore, so a changed file is always hashed again. Following git's racy-clean rule, a file changed within `DIGEST_RACY_WINDOW_NS` of being hashed is not memoized. The fingerprint still binds full content hashes: there is no mtime-only shortcut and no memo across runs. The mtime-keyed `market_store` reader cache is unrelated and unchanged.
- **`inputs_manifest._LegFiles`** reads, hashes, parses and proves each candle file once per manifest build, then drops the parsed rows. Manifest bytes are identical, including for files that are not valid JSON and for files with a UTF-8 BOM (dates are taken from the text parse, proofs from the bytes parse, as before). On a synthetic 114-pair, 125-leg 1d+1h set, the build time fell from 7.2 s to 3.1 s.
- **Hard-linked candidates.** `_copy_inputs` hard-links `data/w1` (except `mart`) and the legacy history caches into the candidate, and falls back to `shutil.copy2` when linking fails. This is safe only because every writer replaces paths: staged files go through `atomic_write_bytes`, ISS pages through temp file + `os.replace`, and history seeding creates new files only. An in-place write would change the serving generation as well. Tests cover this, and the rule is recorded in `packages/data/docs/data-lifecycle.md`.

## History windows follow the refresh horizon (#459)

`PERPETUAL_HISTORY_TILL = "2026-10-27"` was the end of every pair window, so coverage checks and funding-history queries silently left out every live session of active Z6/H7 pairs after that date. It is now a floor, not a ceiling:
- **Coverage.** `pair_window` ends at `min(as_of, leg expiries)`. A pair whose leg expired keeps that deterministic expiry bound, whatever the horizon. If the contract book has no expiry for either leg, the static end remains the ceiling. Nothing else bounds such a pair, and its query identity must not move with the clock.
- **Funding-history queries.** `history_windows.planned_windows` keeps the static start and ends at `max(static end, coverage end)`. Active pairs extend to the horizon and freeze at expiry. Pairs that expired before `2026-10-27` keep exactly their former query identity, cached pages and results.
- **One explicit horizon.** `run_refresh` resolves `as_of` (default today) once, so the plan, history queries and inputs manifest cannot disagree across midnight.
- **Offline determinism.** The refresh publishes the windows in `data/w1/history-requirements.json`, and they are validated against the published queries (candidate barrier included). `ProofFunding`, `pair_data.history_source` and the screener catalog read them from the active generation (one snapshot per proof request) and never use the wall clock. Generations without `windows` use the static windows, so existing workspaces, fixtures and the cohort goldens are unchanged.

Trade-offs:
- The unchanged-refresh fast path applies within one horizon only. A later refresh date is a new plan.
- Active-pair funding queries are fetched again for each new horizon, because equivalent-query reuse correctly refuses a narrower older response. This costs about a dozen pairs × two legs × a few pages.
- Incremental tail segments could remove that cost later, but would add a second query identity per pair. They were not worth that before measuring.
- Research documents that cite the sealed `2026-10-27` baseline describe that historical run and stay as they are.

## The code repository stays public (#456)

The owner confirmed on 2026-12-04 that `vernikr/moex-spread-lab` stays public. This reverses the earlier "keep the repository private" rule in `AGENTS.md`, `README.md` and the CI and data-locality guidance, which now say the same thing as the repository settings. Public visibility covers source code, documentation, synthetic fixtures and the verbatim public VTB tariff documents in `docs/inputs/`. It never covers:
- market data (`data/`, `data-lake/`, marts and caches);
- credentials, account identifiers or private host addresses (`server-spec.redacted.md` keeps `<VPS_HOST>`).

At the time of the decision, `secret-scan --root .` passed, and a scan of all 1033 commits in the history found no GitHub, AWS, Slack or private-key patterns. The credential once embedded in an uploaded agent file was never committed (see `docs/inputs/README.md`). The data-locality options that relied on a private repository still require a *separate* private store; the public code repository is never a data transport.

## Every fill sizes at the day's LQDT close mark (#468)

On 2026-12-04 the owner decided how money is valued when a position is sized: at every fill, the settled free cash is grown by that day's LQDT move, using the day's close mark. This covers `next_open` as well as the close-family fills (settlement, `next_close`, same-day and reference same-bar). The same holds when LQDT is sold to fund a buy and bought back with freed cash. Sizing policy `max-affordable.v5` implements this identically in Python (`_Replay._fill_wealth`) and C99 (`size_proof_metrics`). The `close_fill` kernel flag is removed because the rule no longer depends on the fill family.

- **Accepted look-ahead.** At a `next_open` fill the day's LQDT close is not yet published, so this is formally look-ahead. The owner accepts it because LQDT barely moves within a day: about RUB 12 a day on RUB 30,000. The effect is limited to the money-availability check, and in practice to the one-spread affordability boundary. Spread signals, fill prices and costs stay causal.
- **Preserved.** Posted margin stays nominal and is not invested in LQDT (A-11). A negative free balance never accrues growth. The day's growth is booked once, in `append_row()`. Every other `max-affordable.v4` rule is unchanged.
- **Rejected alternatives.** Option A (per-fill: `next_open` at the previous mark, used from #454 until this decision) was strictly causal but split the rule by fill family. Option B (always the previous mark) and option D (a conservative minimum or buffer) added either a mismatch with close-family fills or a parameter for an effect of a few roubles.

## Fill-bar participation cap and overlapping intents (#508)

Sizing policy `max-affordable-volume-capped.v1` adds one persisted research setting, `entry_volume_cap_percent` (0–100% at 0.01% precision, default 5%), and makes concurrent accepted intents a first-class account state.

- **Canonical cap.** On the actual entry bar, reference volume is `max(positive native spread volume, min(positive near volume, positive far volume))`; the leg candidate exists only when both leg volumes are positive. One intent may take at most exact decimal `floor(reference × percent / 100)` whole spreads. Final quantity is the minimum of that value and capital affordability. Missing/nonpositive volume and 0% fail closed at zero. The preference, policy name, reference rule and accepted quantities participate in report metadata, cache/request identity and `run_id`.
- **Signal/account separation.** Strategy engines no longer size or volume-gate trades and no longer suppress later signals merely because an earlier position is open. While a buy/sell condition persists they emit one independent unit intent per priced signal bar. Priced zero-volume rows remain in rolling history, fill delay, training/validation splitting, marks, funding, margin revaluation and quote-valid exits; only their new-entry cap is zero. Pair, native-calendar and carry adapters permit overlapping holding spans and shared exits while retaining ordered unique entry dates and causal price validation.
- **Shared account ordering.** Each window remains one finite account, with a hard engine capacity of 64 simultaneously open trades. On a row, regular exits run first; surviving margin and entry-priced exit-cost reserves are retained; entries then consume the shared available budget in deterministic intent order; funding applies to every accepted trade live after those events; remaining marks and terminal events follow. Quantity is fixed per accepted trade. Ledger exposure is aggregate (`gross_quantity`, signed `net_quantity`, `open_trades`, `position`) and `peak_margin_rub` records the concurrent event peak.
- **Parity and scope.** Python and C99 use the same ordering, reservations, funding attribution, capacity and rounding. This participation rule is a conservative research assumption, not reconstructed order-book depth, an executable-fill claim, broker margin netting, or trading authority.

## Directory exchange capability is one contract; tests never fake it (#522)

A managed-agent sandbox reported `EINVAL` from `renameat2(..., RENAME_EXCHANGE)` on every writable path, failing 49 data tests in one run and 90 tests plus 43 setup errors in another — all tests that publish a generation, none of them wrong. The refusal is a host limitation, not a product defect, so the handling splits in two:

- **Product keeps failing closed.** `exchange_directories` moved from the data lake into `core.fs_exchange` (the data module re-exports it as the single patch point publication tests already use) and still refuses to publish on a filesystem without an atomic exchange. `config/fs-exchange-contract.json` now names the supported platforms, their syscalls (`renameat2` on Linux, `renamex_np` on macOS) and the errno values that mean "this filesystem cannot exchange" (`EINVAL`, `ENOSYS`, `EOPNOTSUPP`, `EXDEV`). `EPERM`/`EACCES` are deliberately outside that set: they describe a broken environment and must not be masked.
- **Tests stay runnable and honest.** The root pytest plugin `fs_exchange_shim.py` (wired through `addopts`, because pytest 9 no longer reads `pytest_plugins` from `pyproject.toml`) probes the real exchange on the test filesystem once. On a capable host it changes nothing. On an incapable host it installs a three-rename fallback for the session and prints the mode in the report header. The fallback preserves the observable post-condition but not crash atomicity, and a green run under it says nothing about runtime publication on that host.

Rejected alternatives: a product fallback (contradicts the fail-closed publication contract and #466's hard-linked candidates); requiring tmpfs through `--basetemp` (an environment contract every caller must remember, and 64 MB `/dev/shm` in default Docker); per-test `skipif` markers (the failure is one host capability, not 90 separate test defects).

## Plain-double calendar sample z — Wave 1 of #506

On 2026-12-09 the owner approved the #506 simplification program: rounding
divergences are acceptable as long as user-facing numbers keep their target
accuracy (two decimals for displayed money and percentage points); intermediate
quantities are free to drift within that envelope; Optuna winners may be
near-equal (0.01 tolerance); the full scope proceeds gradually in waves
(sub-issues #524–#529).

- **Decision (Wave 1, #524).** The calendar sample z-score is computed by a plain
  IEEE-754 double two-pass with the window shifted by its first element, with
  identical operation order in C (`fast_calendar_sample_z`) and the Python mirror
  (`_compute_sample_z_py`). This retires `statistics.mean/stdev` from the sample-z
  path and the 106-bit double-double machinery from it. C↔Python parity stays
  bit-for-bit (stronger than the 1e-9 z tolerance tier); a constant window yields
  exactly `std == 0` in both implementations. The entry-band levels keep
  `statistics` for now (noted in the perf doc); pair rolling z keeps
  `dd_t`/`SlidingSum` until Wave 2.
- **Accepted drift.** Values differ from the retired exact path by ≤ ~1e-14 in
  z units (measured), far below the 1e-9 tier and the 2-decimal display
  criterion. The cohort golden's `NUMERIC_DIGEST` (9 decimals) is unchanged by
  this wave; `run_id` values may move only if a payload float crosses a
  representable boundary, which the golden test verifies did not happen here.
- **Threshold flips.** By owner decision, `|z|` within ~1e-15 of `entry_z`/`exit_z`
  is assumed not to occur on real data. No epsilon guard is added: shifting a
  threshold only moves the disagreement zone. If a parity test ever catches a
  flip, the Threshold-flip playbook in `docs/performance-optimization.md`
  applies (pin the shrunk example, check the margin, resolve explicitly, never
  widen a tolerance silently).
- **Decision (Wave 2, #525).** The pair population rolling z-score uses the same plain shifted
  two-pass (divisor `n`) in `population_rolling_stats` (Python) and `fast_compute_rolling_z` (C);
  the `dd_t`/`SlidingSum`/Neumaier machinery is fully removed from `_fastcore.c`. This upgrades
  C↔Python parity from "differing in the last bit" (2.2e-16) to bit-for-bit; constant windows give
  exactly `std == 0` (z `None`) on the C, pure-Python and vol-gaps paths. The cohort golden's
  `NUMERIC_DIGEST` stays unchanged. Wide-window O(1) sliding remains a profile-gated option
  (Wave 6), not part of the default path.
- **Decision (Wave 3, #526).** Every money rounding in the sizing path is one plain half-even
  operation at the cent unit: C `round2` (`rint(x*100)/100`) and the Python mirror helper
  `accounting.rounding.round2` (`round(x*100)/100`, `CENT_SCALE` registry constant) are
  bit-for-bit equivalents; NaN/Inf pass through and `-0.0` is preserved. The `exact_round2`
  fast-path/tie-band split, its interned Python `__round__` fallback and the 17 per-call error
  branches are removed. Divergence from `round(x, 2)` is confined to exact decimal tie
  representations (≤ 0.01 ₽, owner decision p.1: not a defect); continuous data shows zero
  differences. `round(x, 2)` sites outside the sizing mirror (spread 8/6 dp and ~100
  accounting/proof sites, #405) are intentionally untouched.
- **Decision (Wave 4, #527).** TWR accumulates as a single natural-log sum (`twr_log`): the
  per-bar factor's log replaces the `frexp` mantissa/exponent pair, and the decay branch folds
  its floor(log2) exponent shift into the sum (`log g = log(above_factor) − x`). The
  `round(mant, 15)` cross-engine quantization moves to the log domain (`round(log_factor, 15)`
  in `annualize_twr`) with the same rationale: the C scalar window and the Python ledger path
  drift by one or two binary ULPs in the accumulated sum, and the 15-decimal grid erases that
  drift (costs ≤1e-13 pp) so fast-vs-reference rankings stay byte-identical. The cohort golden
  digests were re-recorded after diff review: only `rank_score`/`utility`/`by_window_pp` moved,
  each one 9-decimal grid step (+1e-9) from a ~1e-13 pp underlying change; winners, parameters,
  trade indices/quantities and money amounts are unchanged (owner allowance p.3: 0.01).
- **Decision (Wave 5, #528).** The `_fastcore` build fingerprint hashes the exact compile-flag
  list, so a flag-only change rebuilds every cached binary (tested end-to-end). Release math
  flags become `["-O3", "-fno-math-errno"]`: the errno store was keeping `sqrt` in a libm call;
  dropping it is **bit-identical** on every kernel workload (population z, calendar z, scalar
  sizing ledger and accepted trades) and 12–19% faster. Rejected with measurements:
  `-fassociative-math` (+`-fno-signed-zeros`, `-fno-trapping-math`, `-freciprocal-math`) is
  13–33% faster but changes 65–93% of z values against the Python mirror — it would break the
  bit-for-bit C↔Python merge gate that Waves 1–2 restored, so parity wins over the remaining
  speed; `-ffast-math`/`-ffinite-math-only` stay rejected (FTZ/DAZ is process-wide, `isfinite`
  and NaN-marker semantics change, FMA contraction contract). Any future flag change goes
  through the fingerprint and this record, never silently.
- **Decision (Wave 6, #529).** The pair rolling z gains an O(1) sliding path, gated by the
  deterministic product test `n · lookback ≥ ROLLING_Z_O1_PRODUCT` (4e6, registered constant
  pinned against the C `#define`): minute-timeframe workloads (n ≈ 2·10⁵–10⁶ bars, lookback up
  to 240 candles) cut the z share of a full search from ~7–45 minutes to seconds. The sliding
  sums shift by the segment anchor (the window's first element at the last full recompute,
  every 1024 slides), so constant windows stay exactly `std == 0`; measured drift vs the
  two-pass is ≤1.0e-13 z-units with 0 threshold flips on 1M bars (playbook assumption holds).
  C and the Python mirror run the same schedule and operation order — bit-for-bit parity at
  O(1) scale. Small/1d/1h workloads stay on the shifted two-pass, so every existing golden is
  untouched. The calendar sample z keeps the O(w) two-pass: eligibility gaps break the sliding
  contiguity the O(1) bookkeeping needs.
- **Parity tiers for later waves.** New-vs-new comparisons use: z abs 1e-9;
  `annualized_excess_pp` abs 0.005 pp; money abs 0.005 ₽; discrete values exact.

## Liquid sub-period for pair history (2026-12-11, #602)

**Owner decisions (issue comments, 2026-12-11).**
- Liquidity per bar is `r_t = min(V_A, V_B) / Q_t`, with `Q_t = floor(initial_capital_rub / margin_t)` and the default capital of 30,000 RUB. The margin comes from the existing constant-10% method at one contract.
- `r_min = 100 / entry_volume_cap_percent`. Changing the cap changes the selected sub-period; this coupling is documented in the dialog and in `execution-proof.md`.
- Zero or invalid bar volume counts as zero. The log variant floors pair volume at one contract. `Q_t = 0` fails the bar.
  - Implemented on every path (#640, 2026-12-13): pair candles and H1 candles parse missing, non-numeric, non-finite or negative volume to `0`. No path voids a bar any more; a zero-volume bar cannot enter a trade, and the liquidity search counts it as zero.
- Kadane with no positive sum is `unavailable`. It never falls back to full history and never simulates one bar.
- Warmup is a hard cut: `W` bars before `L` feed signals only. They do not enter trades, the account, metrics, LQDT or funding. Missing warmup or a too-short `[L,R]` is a hard error. This supersedes the earlier "hard cut for v1" reading in favour of the signal-only warmup.

**Consequences and boundaries.**
- Pilot boundaries A-02 and A-04 are not touched. The default `full` keeps every existing result.
- Scope covers both universes (#669). Pair windows score the thinner leg's volume; calendar windows score their own native spread volume against the catalog margin, through the same scorer. A calendar window without native spread volume is unavailable, never full history.
- The liquidity timeframe may differ from the strategy's timeframe in either direction. `[L,R]` is mapped by session date, inclusive at both ends. Missing liquidity-timeframe data is `unavailable`, never a fallback to `global`.
- Carry (funding-only) strategies with a liquid plan raise an explicit error rather than running on full history.
- `r_min` and `Q_t` are not UI settings. Fake-volume protection is out of scope for v1.
- Implementation of the #640 follow-ups (2026-12-13, not owner decisions):
  - `Q_t = 0` scores `-1` in both variants. The log variant used `-inf`, which cut the Kadane segment at that bar and was not comparable with the discrete variant.
  - Cohort landscape and seed use the same search box as the tuner: `search_parameter_bounds` restrict the axes in `prepare_cohort`, not only in `run_tuning`.
  - The chart z-score runs over the warmup before L, as the plugin does. The chart shows bars from L on, with values from the first bar at L.
  - `browser-smoke.yml` also runs on a push to `main` when `packages/web`, `proof`, `strategies` or `core` change. The weekly schedule stays.

## Per-bar replay context and recorder boundary (#615)

`position_sizing.py` was already at 5,334 tokens before the per-bar context and replay-recorder strategies were introduced. Keeping those cohesive types and mode-specific recording behavior in that module would exceed its 6,000-token hard ceiling. `replay_context.py` now owns the frozen per-iteration `BarContext`, its mutable fill counters, and the rich/metrics recorder strategies; the sizing state machine stays in `position_sizing.py`. This is a structural split only: Python/C sizing, ledger and trade payload parity remain the acceptance contract.

