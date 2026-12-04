# Daily perpetual funding contract

This is the contract of the daily research model, not a broker settlement or intraday clearing adapter. Funding eligibility is independent of turnover (#412). Market execution eligibility is a separate question.

## Evidence and units

For a position held at the applicable clearing:

`funding_rub = -signed_near_position * published_SWAPRATE * near_lot_size * contracts`

A positive signed position means long the perpetual. Positive SWAPRATE therefore debits a long and credits a short; a negative rate reverses the payment. Use the published **RUB** SWAPRATE, not an indicative position-level payment, a price-point rate or a foreign-currency rate. Do not apply the contract price multiplier or an FX conversion a second time.

The April 2026 [MOEX guide](https://fs.moex.com/f/22748/faq-vechnye-fjuchersy-20082025.pdf), sections 7–8, 12–14 and 22, establishes position-at-clearing eligibility, explicit zero, publication in trading results and multiplication by the contract lot. The following groups cover the registered perpetuals:

| Perpetuals | Relevant source | Unit interpretation |
| --- | --- | --- |
| CNYRUBF, USDRUBF, EURRUBF | [Currency perpetuals](https://www.moex.com/a8141); historical methodology below | RUB per currency unit; multiply by the applicable contract lot |
| SBERF, GAZPF | [Equity perpetuals](https://www.moex.com/a8805); guide sections 13 and 22 | RUB per underlying unit; funding and dividend adjustment are different components |
| IMOEXF, RGBIF | Guide sections 3, 12–13 and 22 | RUB funding unit and contract lot, not an extra tick-value multiplication |
| GLDRUBF, SLVRUBF | Guide sections 3, 12–13 and 22 | RUB per underlying unit and applicable contract lot |
| BTCUSDF | [Crypto-index perpetuals](https://www.moex.com/a9375) | SWAPRATE is already RUB despite USD quotation; BTCUSDF's funding lot is 1, not its 0.001 BTC economic exposure |

Lots come from validated contract inputs, not a second hardcoded production table. Current lot values are not evidence that the same terms applied throughout an earlier period. A historical change requires effective-dated inputs or an explicit unsupported interval. The source formula does not authorize replacing missing ISS data with zero.

## Historical boundaries

- **Before 2022-12-05, currency perpetuals:** the [March 2022 methodology](https://fs.moex.com/f/16447/perpetual-futures.pdf), pp. 2–4, describes a TODTOM-derived swap-points component in EOD variation margin, distinct from intraday mark-to-market. Its fallback when the underlying TODTOM rate is unavailable is not proof that an absent downloaded historical SWAPRATE is zero.
- **From 2022-12-05:** [MOEX notice n52418](https://www.moex.com/n52418) replaces that currency component with stabilizing funding. The timeline forbids estimating a gap across this boundary. Unavailable older swap-points evidence remains an explicit error, not a reconstruction using modern parameters.
- **Before 2026-03-23:** do not apply the present 23:50 clearing clock to historical sessions. Daily source session labels and the relevant published rate are the model's inputs.
- **From 2026-03-23:** the [unified-session rules](https://www.moex.com/ru/derivatives/unified-trading-session) move mark-to-market clearing to 23:50–00:30 and distinguish T+1 cash settlement. Daily economic accrual is not a representation of exact intraday limit availability or the broker's cash-posting timestamp.

Changes to funding-formula parameters are reflected in published historical SWAPRATE; this model does not recalculate that rate from today's K1/K2. Retrospective midpoint estimates are a separately disclosed research policy, not an exchange rate-determination rule or an observed strategy signal.

## Temporary supported FX calculation scope (#423)

`fx-funding-support.v1` supports CNYRUBF, USDRUBF and EURRUBF calculations only from **2022-12-05 inclusive**. Source query windows and raw history remain unchanged. An overlapping calculation window is explicitly clipped before any signal warm-up, position or basis/P&L accumulation; the effective window starts flat. Wholly excluded windows are `historical_fx_swap_unsupported`, not an instruction to redownload data or assume zero charges. Explicit unsupported calculation dates/prefix requests fail. Minimum observations, strategy warm-up and settlement checks still apply to the supported suffix.

Catalog and result provenance distinguish original source/request coverage from effective calculation coverage and name the policy. Calculation-code digests invalidate persisted catalogs/results when this policy changes. Price-only warm-up outside the effective window is not used. Normalization and carry studies retain original hashes, not fabricated shortened query identities.

Manual refresh retains the original candle requirements (including old prices) and exact history query identities for supported windows, reporting affected calculation ranges separately. Funding-history requirements used only by wholly unsupported pair windows are omitted from the plan; retained raw pages are not deleted. Shared queries needed by supported suffixes still retain their original full source ranges. Every published funding row inside supported scope must have a finite numerical rate; null/non-finite values block publication, whereas explicit zero passes. Pre-boundary nulls remain null and are retained only as source history, not as supported charge evidence. Cursor/receipt/identity verification and all-or-nothing activation are unchanged; no catch-all error-to-exclusion fallback is allowed. This temporary boundary does not solve unrelated interior candle gaps (#422), prove complete independent session calendars, or authorize TODTOM reconstruction. Removing it requires verified historical charges and effective contract/settlement rules.

## Sessions are not weekdays

The [weekend-session launch notice](https://www.moex.com/n92862) and [SPECTRA documentation](https://ftp.moex.com/pub/ClientsAPI/Spectra/Docs/p2gate_ru.html) distinguish additional weekend sessions from independent cleared trading days: no separate funding/clearing is performed in the additional session, which belongs to the next trading day.

This does **not** mean every Saturday is non-clearing. An exceptional working Saturday may be a normal cleared trading day. Conversely, an observed candle is not by itself evidence of an independent clearing. Do not infer the calendar from weekday numbers, either leg's turnover, or absence of trades.

The existing explicit no-clearing exception covers 2025-08-16/17 for IMOEXF, GAZPF, SBERF and GLDRUBF. It is not a generated calendar for all subsequent weekends. Unclassified missing events must fail rather than acquire a fabricated zero or an unsupported clearing. A future broader calendar needs authoritative event/session evidence, not a blanket weekend rule.

The same confirmed dates also choose the LQDT benchmark mark. A candle on one of them, where no same-date LQDT close exists, is marked with the prior daily close for **every** pair family, not only perpetual pairs: dated calendars and cross-contract pairs (`GLZ6/GLH7`, `MXZ6/MMZ6`, …) keep those rows, and the catalog's `calculation_coverage.observations` matches the normalized series. Any other weekend candle without a same-date LQDT close is still dropped from the normalized series, and that applies to every family.

## Coverage, timing and failures

Resolve the perpetual timeline independently of the quarterly leg. Required pre-run coverage includes all perpetual sessions within the overlapping input bounds of the pair: candle bounds for price strategies, history bounds for settlement carry. An interior far-leg gap cannot remove a funding requirement. Dates outside the possible pair span are unrelated, not missing funding for that pair.

Executable entry/exit is applied before the daily funding event. A position closed before that event pays/receives nothing there. A terminal valuation is not an executable close and does not erase an existing funding obligation. This is a daily ordering convention, not evidence that a particular intraday fill was before a historical wall-clock cutoff.

Keep these states distinct: no position; published zero; an evidenced no-clearing session; missing/invalid rate; and no new trades. Missing required rates and settlement prices fail closed, including direct carry evidence resolution. Prefix calculations validate only the required events through their cutoff. Daily rates are never applied once per hourly bar; the funded hourly route remains unsupported without an event-level adapter.

## Limits of assurance

Source/rule mapping and deterministic daily replay tests do not establish a complete effective-dated contract/calendar registry, reconcile actual broker statements, or implement T+1 cash availability. These are material limits of the current model, not permissions to infer unlimited liquidity or funds. #412 must distinguish verified daily turnover-independence from any remaining historical event/contract evidence gap before closure.
