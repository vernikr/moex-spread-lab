# MOEX ISS ingestion: non-obvious findings

This records the source distinctions behind the fail-closed intake contract.
See [data lifecycle](data-lifecycle.md) for publication and receipt rules and
[historical pair intake](historical-pair-intake.md) for the supported workflow.
These observations are not permission to manufacture missing bars or funding.

## Dates are different clocks

* RFUD history `TRADEDATE` is a trading/settlement date; candle `begin` is a
  civil timestamp. Their daily date sets are not interchangeable.
* From 16 August 2025, eligible non-currency futures weekend sessions belong
  to the next trading day. There is no clearing/settlement during or after
  that weekend session; perpetual funding is not calculated there.
  Official notices: [launch](https://www.moex.com/n92862),
  [test versus production dates](https://www.moex.com/n92346),
  [actual first weekend](https://www.moex.com/n92907).
* A live four-perpetual check for 15–19 August 2025 returned history dates
  15/18/19 but candle civil dates 15/16/17/18/19. Therefore requiring a history
  row for every candle civil day falsely rejects real weekend candles.
  This does **not** justify a universal weekend-to-Monday mapping, nor an
  assumption that every absent date is a weekend or holiday.

## Envelopes are not inventories

* History `.../history/engines/futures/markets/forts/securities/{sec}.json`
  has `TRADEDATE`, `SECID`, `BOARDID`, `NUMTRADES`, `VOLUME`, `SETTLEPRICE`.
  The request identifies a SECID and market, not a BOARDID; rows retain their
  published board identity. Downstream EOD consumers require one row per
  `TRADEDATE`, so pagination validates the cursor total against raw rows first,
  then collapses only exact duplicate rows on the same date. If any field differs
  (including `BOARDID`, `SECID`, `SETTLEPRICE` or `SWAPRATE`), intake fails as
  structurally ambiguous: there is no last-row-wins or implicit board preference.
  Actual paginated rows, not endpoints alone, establish the observed inventory.
* `history ... /dates` and live `... /candleborders` are availability envelopes,
  not lists of expected rows. CRU3 history spanned 2022-11-02–2023-09-21;
  observed candle borders started only 2022-11-16 (hourly 14:00) and ended
  2023-09-21 (hourly 13:00). One cannot derive full candle coverage from either
  endpoint pair. See the [official ISS reference](https://www.moex.com/files/4be999zbzp80bx2bgmwayrtyx0).
* A mistaken non-history `dates` route can return HTTP 200 with unrelated
  blocks. Validate block names, columns and identity, not just HTTP success.
* Validate candle pagination/receipts and history pagination independently.
  Probe missing candle evidence for positive-trade history rows and fail
  closed on unresolved acquisition gaps. Do not substitute civil-date equality
  for these checks. Legitimate source gaps are not synthetic candles.

## Funding is not turnover

* Held positions incur funding even if no trade occurs on that day. Positive
  turnover is not a funding prerequisite. `VOLUME` and `NUMTRADES` diagnose
  missing trading evidence; they must not gate held-position financing.
* Settlement prices and volume do not replace perpetual `SWAPRATE`. Never
  transfer funding between different contracts or invent authoritative daily
  historical funding from a methodology formula.
* FX perpetual funding methodology became effective 5 December 2022:
  [official notice](https://www.moex.com/n52418). Earlier windows without
  confirmed funding are unsupported, not zero-funded.
* Methodology documents describe `Round(SwapTodTom / N1 * N2, 4)`; SPECTRA
  6.18 documents `f07.SWAP_RATE`. Neither is itself an authoritative historical
  daily backfill. Sources: [methodology](https://fs.moex.com/f/16446/prezentacija-vechnyy-fjuchers.pdf),
  [SPECTRA release notes](https://fs.moex.com/f/16399/release-notes-6.pdf).

## Publication and remaining scope

Global download means all fully validated ready input data, or no publication;
HTTP success or a partial manifest is not enough. Reuse must preserve source
receipts and verified generation identity. An unchanged refresh may correctly
report `applied=false, unchanged=true`; offline-only mode cannot test a network
refresh/reuse path. Use a forbidden opener to prove no network is attempted.

Candle gap filling for backtests is deferred to #430. This document introduces
no interpolation, independent-calendar requirement, new funding fallback or
relaxation of missing-data checks.
