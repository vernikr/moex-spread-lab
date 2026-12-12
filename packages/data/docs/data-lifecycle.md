# Local data lifecycle and verified candidate archival

`packages/data` owns the local, git-ignored market-data footprint: the on-disk
layout, the read contract consumed by offline modules, whole-generation input
publication, and read-only storage monitoring with explicit verified archival.
All market data is local-only under rights assumption `A-05`, must never be
committed and is never redistributed. Paths below are relative to a run `--root`.

## On-disk layout

| Path | Content | Posture |
|---|---|---|
| `data/w1/candles/`, `data/w1/candles-screen/` | normalized `iss-candles.v1` source JSON used for intake and mart construction | `active_input` |
| `data/w1/current-intake.json`, `data/w1/historical-contracts.json` | current contract snapshot and fallback terms; hashed into proof provenance | `active_input` |
| `data/w1/*-cache/`, `data/benchmark-cache/` | resumable intake caches; the RUONIA source feeds the mart snapshot at build time | `rebuildable_cache` |
| `data/mart` → `data/w1/mart` | verified columnar runtime generation | derived runtime |
| `data/analytics/` | runtime settings, screen/run histories and user state (not market data) | `derived_runtime` |
| `data-lake/` | verified Parquet mirror of the JSON series with its authoritative `manifest.json` (`market-data-lake.v1`) | derived mirror |
| `data-lake/raw/` | retained raw ISS response bodies as exact `.json.zst` files | TTL retention |
| caller-selected root outside `data/` and `data-lake/` (e.g. `../archives`) | verified `.tar.zst` archives, receipts, plans, apply journals, catalogs | `archives_and_evidence` |

## Storage authority and compatibility

The normalized legacy JSON under `data/w1/candles*` remains the canonical
refresh/build input. Global refresh validates and publishes it with source
receipts; `build-mart` reads it to produce a derived mart. The format is still
consumed by `MarketDataStore`, `resolve_candle_source`, and the mart builder, so
it is not a retirement candidate while those compatibility paths remain.

`data-lake/manifest.json` is authoritative only for the optional Parquet mirror:
a dataset record binds identity, row range, source-page provenance and the exact
legacy path plus `legacy_sha256`. `MarketDataStore` uses a registered Parquet
copy only while that exact legacy file still matches its recorded hash; otherwise
it falls back to JSON. `data-import-candles`, `data-verify`, and `data-compact`
maintain this mirror. The mirror is an acceleration/compatibility backend, not a
replacement authority for the active refresh inputs.

`data/w1/mart` is a verified, immutable derived generation. `MartReader` and the
HTTP proof/catalog routes consume it only after manifest and table verification;
readers pin one generation rather than mixing files across publication. It is a
serving snapshot, not a substitute for the legacy source JSON or its receipts.

### Consumer inventory

- Candle JSON is read by `MarketDataStore` (used by the pair screener and calendar
  H1 readers), the shared `resolve_candle_source` / inputs-manifest path, and
  `build_mart`. The server prefers the mart when available; JSON stays the
  compatibility and refresh/build authority.
- The optional Parquet mirror is consumed through `MarketDataStore` only. Its
  `legacy_sha256` binding is checked before a read; the `data-import-candles`,
  `data-verify`, and `data-compact` commands are its supported maintenance API.
- The mart is consumed through `MartReader` and the `strategies.mart_sources`
  indexes shared by proof/catalog and calendar routes. Contract rows, benchmark
  marks, and history pages are taken from that verified snapshot when active;
  legacy JSON/history-cache readers remain as compatibility or no-mart paths.

## Bar read contract

Offline readers consume `BarSeries` — normalized candle rows detached from
storage — through the `BarStore` protocol. HTTP proof and catalog requests require
a verified mart; they never select this legacy route. Non-HTTP compatibility and
intake readers still use `MarketDataStore` to route a legacy JSON path:

1. a registered Parquet dataset whose record names this exact file and whose
   recorded `legacy_sha256` still matches the current file reads as `parquet`;
2. otherwise `legacy_json` reads the `iss-candles.v1` JSON directly.

Callers may project columns; both backends restore the same provenance
(`source_path`, `source_sha256`, price-proxy semantics), so the physical
backend never changes normalized output. H1 selection prefers `candles-screen`,
then `candles`, then `candles/1h`. A changed source file, an unimported series
or a missing lake transparently falls back to JSON; offline readers never
touch the network.

## Writers into `data/w1`

Active inputs are changed only by complete-generation publication. Global refresh
stages a candidate, holds the exclusive `dataset_lock`, writes receipts and the
inputs manifest, re-verifies required history and the mart, then atomically
publishes the full generation. `build-mart` is an offline whole-generation
publisher too: it copies/links unchanged inputs, rebuilds and verifies the mart,
and atomically exchanges the complete `data/w1` directory. Neither command
rewrites an active candle, contract or manifest file in place.

- The legacy `data-refresh` CLI and its watermark merge (`refresh_merge.py`)
  are retired because they rewrote `data/w1/candles` outside the lock and
  without receipts.
- Runtime readers never fetch or write. A missing H1 series is reported as
  `no_local_h1_file` (or `no_local_file` for metadata-only reads), not
  downloaded into `data/w1/candles/1h`.
- The mart holds one copy of each `{secid}_{timeframe}` series, chosen with the
  shared reader precedence: `candles-screen`, then `candles`, then `candles/1h`.
- Unchanged source files are hard-linked into a candidate where supported (and
  copied across filesystems). Any write to a linked candidate path must use
  atomic replacement (`atomic_write_bytes`/`_json`, temp file + `os.replace`)
  or create-only semantics; never open an existing file for writing. Otherwise
  the active generation would change through the shared inode (#466).
- `iss-intake`, `iss-candles`, `benchmark-lineage`, inventory reports and
  storage-budget reports are standalone tools, not generation publishers. Their
  output paths must stay outside `data/w1`; the CLI rejects attempts to write
  there. The `benchmark-lineage` source cache must also stay outside the active
  generation. The resumable ISS candle-page cache may live under a dedicated
  `*-cache` directory (the default is `data/w1/candles-cache`), never beside
  serving candle files; cache pages are replaced atomically. Cache contents are
  rebuildable and are not canonical candle inputs. The in-repository `scripts/`
  tree has no direct active-generation writer; any future script must preserve
  the same boundary. External writers to active `data/w1` are unsupported.

ISS page-cache rules used by the refresh:

- candle and history page caches are bypassed for ranges that reach the
  current Moscow date;
- historical pages need a non-future request-start timestamp on a Moscow date
  later than the requested end date. They do not expire by age;
- an unknown or invalid vintage causes a refetch;
- intake results list whether each page came from `cache` or `network`;
- history pagination needs a consistent ISS cursor total and exactly that many
  returned rows. Candles use ISS's short-page termination. Both must complete
  before use;
- offline history readers reject missing or unverified pages without
  downloading;
- reconciliation with ISS is explicit and never runs automatically;
- calendar windows and the proof catalog track changes in page eligibility.

Lake maintenance:

- retained raw ISS bodies under `data-lake/raw/` are verified by SHA-256
  identity. Unpinned entries expire after a default TTL of 30 days;
- `data-verify` checks every registered dataset and raw body;
- `data-compact` rewrites datasets as canonical Zstd Parquet files;
- `data-import-candles` performs a one-off verified import of legacy JSON
  (`--replace` must be passed explicitly).

## Storage budget and archival

Monitoring is read-only; nothing deletes without an explicit, verified command.

- `storage-budget --root . [--archives-root …] [--max-allocated-bytes N]`
  reports logical/allocated bytes per disjoint scope (`data`, `data-lake`,
  external archives) across retention classes — active inputs, rebuildable
  caches, archive candidates, derived runtime and analysis results, raw and
  retained lake — plus TTL dry-runs. Exit code 2 signals an exceeded explicit
  budget; a budget alert triggers review, never deletion.
- `data-inventory [--fast | --hashes --output …]` builds the pinned SHA-256
  inventory manifest consumed by archival commands.
- `data-archive --manifest … --archive … [--apply]` archives only
  `rebuildable_cache` files into a verified, manifest-embedded tar outside
  `data/`; sources are removed only after full member verification.
- `data-archive-candidates` plans, archives and — in a separate maintenance
  window with writers stopped — applies reviewed archival of the selected
  non-runtime groups. Every step is plan-bound and revalidated against current
  file hashes, excludes source paths registered in the default `data-lake`
  manifest, publishes no-clobber archives and receipts, records a durable
  apply journal, and requires an advisory lock. This retired CLI's internal
  API does not discover separately configured lakes; inspect their manifests
  and protect their sources separately before use. Restore into a new empty
  staging directory and compare restored sizes and SHA-256 against the
  embedded manifest before copying anything back.
- `archive-catalog --archive … --review-date … --output …` verifies each
  archive against its receipt and all member hashes and publishes a dated
  recovery catalog. Keep archives, receipts, plans, journals and catalogs
  together; a review date is not an expiry, and recovery archives for removed
  sources stay protected.

### Explicit global refresh publication

The global refresh provider is mandatory and is connected to the existing ISS candle
pagination at the web route. Network access is user-triggered only; offline mode
short-circuits before retrieval. Historical windows are intersected with the known
instrument lifetime, not excluded merely because the contract has expired today.
An empty response is uncertain/missing required history, not `not_applicable`.

Downloads are validated in isolated staging. Resume markers bind the current plan,
serving input hashes and check date to hashes of actual staged files. Existing valid
coverage is reused; extensions use the observed-session overlap helper. Shared legs
are requested over their union of required windows once per refresh.

Global publication constructs a complete replacement `data/w1` directory containing
candles, retained reference inputs and `inputs-manifest.json`. Linux `RENAME_EXCHANGE`
and macOS `RENAME_SWAP` switch the entire directory in one operation. Unsupported
platforms/filesystems fail closed; there is no per-file fallback. The syscall and the
refusal classification live in `core.fs_exchange`; the shipped policy
`config/fs-exchange-contract.json` names the supported platforms and the errno values
that mean "this filesystem cannot exchange" (`EINVAL`, `ENOSYS`, `EOPNOTSUPP`,
`EXDEV`) as opposed to a broken environment (`EPERM`, `EACCES`). Sandbox filesystems
(overlayfs, virtiofs/gRPC-FUSE, 9p, gVisor, NFS) refuse directory exchange; the package
suites then install the test-only fallback from `fs_exchange_shim.py` and state the
mode in the pytest header. A green run under that fallback is not evidence that
publication works on such a host at runtime. HTTP read/proof
requests hold a shared advisory lock on the repository directory; publication takes
its exclusive counterpart, so a multi-leg request cannot straddle the switch.
CLI consumers performing multi-file reads concurrently with publication must use
`dataset_lock(root)` as well. All timeframes follow the same staged validation and publication contract.

`manifest_path` prefers the co-published `data/w1/inputs-manifest.json` and falls back
to the pre-publication `data/inputs-manifest.json` for existing workspaces. Consumers
must use the manifest reader, not hard-code the legacy path. Attempt reports record
check time separately from candle coverage and do not mutate dataset version markers
on an idempotent check. One missing required segment blocks the entire apply.

The live refresh adapter uses `truststore` for the operating system's TLS trust
policy (including macOS Keychain), scoped to its own HTTPS requests. It never
installs a new CA, disables certificate/hostname checks, or globally patches SSL.
Certificate verification errors are non-retryable `tls_error` failures, not source
refusals. Cancellation is checked between ISS pages as well as before publication.

The settings dialog offers a separate missing-data retry after a failed global
refresh. It uses the same global pipeline: retained staged segments are
reused until the final integrity barrier; only missing or previously invalidated
segments are fetched. Reuse requires the same required-set plan, local input baseline and
staging date. A changed scope, baseline or date can require a fresh download.
Staging retention is one scope only: each scope directory under
`data/analytics/refresh-staging/` is keyed by plan, local baseline and date, so a
directory from another scope can never be resumed. Preparing a scope deletes every
other scope directory, and the current one is kept for the missing-data retry.
Neither action publishes a partial set; automatic transient-error retries are
bounded, and there is no background retry loop.

Resume only checks safe file membership and presence. Full checksum, candle
semantics and per-window coverage validation runs once per unique staged file
when the complete required set is collected, immediately before publication.
Invalid segments block the whole apply and lose their completion marker for
the next manual retry. Validation does not rewrite retained candle files.

Live global refresh also requires exact contract specifications. Missing or
invalid lot size, tick size/value, margin or source vintage blocks publication,
even when all candles exist. Exact ISS rows keep their receipt/source identity;
an empty response for an expired instrument is not permission to borrow another
contract's terms. Existing specifications retain current-intake precedence over
historical fallback. Candle coverage and specification completeness are reported
separately; neither is a guarantee of research or execution readiness.

### Immutable columnar data mart

`moex-spread-lab build-mart --root .` builds and verifies a local-only
`msl.data-mart.v1` candidate. It requires a complete, correctly hashed inputs
manifest, required contract terms, cache directories and LQDT lineage; missing
or corrupt required inputs fail without switching the active generation. It
makes no network requests. ISS history page eligibility is evaluated once at
build time against a single Moscow-aware clock; page identity and eligibility
are retained alongside typed history rows. Identical inputs and eligibility
produce the same `mart_sha256`.

The mart lives inside the immutable `data/w1/mart` generation; `data/mart` is the
relative `w1/mart` link. Refresh and the offline command build and verify the
candidate first, then exchange `data/w1` once under the dataset lock. Readers
pin the generation under the shared lock and verify its manifest and Parquet
checksums. Cached readers revalidate generation and table file signatures before
reuse; incomplete or corrupt active marts fail closed. HTTP proof, catalog,
coverage and diagnostic probes require the mart. History, candle, contract and
LQDT reads use `MartReader`; an unindexed hourly candle is not fetched or parsed
as a fallback. Direct non-HTTP legacy compatibility remains in `MarketDataStore`.
RUONIA is snapshotted into the mart at build time; its source content hash
contributes to the epoch and calendar calculations fail closed when the
snapshot is absent. The relative mart link is the only permitted symlink in
private workstation benchmark data copies.

### History completeness evidence in the mart

History pages retain the source cursor total and page index alongside receipt
identity. Runtime history reads reconcile these totals across pages and require
the exact reported row count; a missing later page is an error, not end-of-data.
Pages without valid cursor evidence remain available for provenance but cannot
serve a verified history query. This proves retrieval of the source response,
not that every calendar date must have a source row or a funding payment.

Marts built before cursor preservation must be rebuilt explicitly with
`moex-spread-lab build-mart --root .` before history-backed calculations can run.
This is an offline atomic rebuild from retained source caches, not a network
refresh. If the retained pages themselves lack evidence or later pages, explicit
online intake is required; no runtime reader repairs them silently.

### Required published funding history in global refresh

The explicit live provider derives exact history queries for both legs of funded
perpetual pairs, in the `pair_history_folder` namespace, and deduplicates them
across pairs and timeframes. Each refresh has one explicit horizon: its `as_of`,
which defaults to the refresh date and is resolved once per run. A pair's
coverage window (`pair_window`) ends at `min(as_of, leg expiries)`. The static
end in `universe.HISTORY_WINDOWS` (`PERPETUAL_HISTORY_TILL`) is no longer a
ceiling (#459). It remains one only when the contract book knows no expiry for
either leg. The funding-history query window
(`history_windows.planned_windows`) keeps the static start, and its end is
`max(static end, coverage end)`:

- an active pair includes every session up to the horizon;
- once a leg expires, the end freezes at that expiry;
- a pair that expired before the static end keeps its historical query
  identity and cached pages.

The refresh publishes these windows in `data/w1/history-requirements.json`
(`windows`, checked against the published `queries`). Offline carry and proof
readers resolve their query window from that file
(`history_windows.history_window`), never from the wall clock, and fall back to
the static window for generations that predate it. An offline rebuild is
therefore bounded by the verified active generation. A candle lifetime
intersection does not change the history URL a consumer expects. The unchanged
fast path still applies within one horizon. A later horizon is a new plan, and
its active-pair queries are fetched again, because an older, narrower response
cannot cover them.
Calendar-only history requirements remain a separate universe and are not inferred
from this funding list.

Each required query reuses only a verified complete closed-range response, or
fetches missing pages into the refresh staging area. Cursor totals, indices, row
identity, dates and required field presence are checked. An empty required
instrument response or an incomplete response blocks the entire apply. Valid
staged queries survive a failed attempt for the next explicit retry. Cancellation
never activates a partial generation; there is no implicit runtime download.

Raw funding responses are retained as **active inputs** under
`data/w1/history/{carry-history-cache,carry-screen-history-cache}` together with
`data/w1/history-requirements.json`. On first migration, existing legacy folder
contents are copied into the candidate; the legacy serving folders are never
modified by refresh. Candidate construction revalidates the exact required-query
inventory against the refresh plan and the retained pages before building its
mart. The whole `data/w1` directory is still activated in one atomic exchange.
The mart retains the historical logical page names (`data/carry-*-cache/...`),
so existing proof provenance and queries do not depend on a physical relocation.
Once present, generation-owned funding pages take precedence during offline
rebuilds and further refreshes; legacy external funding caches are not merged
back over the generation.

A report's `validation_scope=complete_source_response` means all source rows
were retrieved, not that an independent clearing occurred on every calendar
date. Published zeros and null rate values are retained separately and counted
in the report; an absent source row is not fabricated. Funding calculations keep
their missing-rate/session failures. This intake change neither fills missing
rates nor proves clearing semantics, effective historical contract terms, or
that every funded hourly route is supported (see #412). Those economic evidence
checks must not be weakened to make refresh succeed.

### Equivalent-query reuse without forged source responses

When an exact required history query is unavailable, explicit refresh may reuse
an original response for the **same SECID** from any registered history namespace.
It must pass offline full pagination/cursor validation, receipt eligibility,
source URL/field checks and required-column checks. A dated leg requires its own
settlement prices and volume, not a perpetual's SWAPRATE column; a funded leg
still requires SWAPRATE. Nothing is copied between different contracts.

The source query must cover the requested interval. A narrower query is admissible
only when the target's exact ISS description proves its first-trade and expiry
dates and the source covers the entire relevant instrument-life intersection.
Observed first/last rows, candle volume, guessed listing dates and a tick-size donor
are not lifetime evidence. The description URL and response hash remain attached.

Reuse writes an explicit `data/w1/history-views.json` descriptor, not fake ISS pages
with rewritten URLs or invented cursors. Original response bytes are retained
unchanged under their original query names in generation-owned history. All three
legacy history namespaces are promoted on first migration so that adding calendar
source pages cannot shadow or drop the rest of the calendar snapshot.

Every rejected reuse candidate is recorded in that query's refresh report as
`equivalent_rejections` (candidate page and exception reason), and the key is
present only when a candidate was rejected. Retained raw pages are purged only
on a typed `IssHistoryStructureError`: a malformed block, a short, long or
non-list row (ISS history rows are decoded strictly and never truncated or
skipped), a bad or changing cursor, an incomplete row count, or a non-JSON body.
A transport failure keeps them, whatever its message text. Before any manifest
has been published, `coverage_health` reports a local preview with
`published: false` and `manifest_sha256: null`, not a digest of a document that
was never written.

The final candidate rechecks each view's exact target, lifetime evidence and bound
source-page checksums; the mart binds the descriptors in its canonical manifest.
Runtime individual and batched history readers read the original mart pages,
recheck source identity/cursors/checksums/columns, filter only to the target dates,
and expose original source-query lineage in result provenance. No absent date,
optional field or rate is synthesized. Failed or unproven reuse falls back to the
normal explicit download; failure still blocks the entire global publication.

### Candle retrieval exhaustion

`fetch_candle_series` advances the ISS `start` offset by the number of rows
actually received and continues after a short non-empty page. An explicit empty
page terminates retrieval. A non-empty page at the requested page limit is an
error, not a successful partial result. Cached short pages alone do not terminate
a later retrieval; its terminal query must also be obtained or reused under the
existing cache-vintage rules.

Returned `retrieval` metadata (`iss-candle-retrieval.v1`) declares only that this
query was exhausted, with the terminal offset. It does **not** certify source
calendar completeness, explain missing candles, or attest that an existing
merged file was retrieved completely. `coverage_status=available` remains an
observation-availability label, not a completeness certificate. Daily and hourly
candle timestamps must not be assumed to share trading-date semantics. No absent
bar is synthesized by this retrieval contract.

### Verified candle inventories

Explicit global refresh no longer trusts endpoint dates in an existing candle
file. An `iss-candle-inventory.v1` record binds the instrument, board, interval,
requested range and normalized OHLCV inventory to the exact received JSON bytes
of every source page, including the terminal empty page. Receipts retain their
original URLs, timestamps, SHA-256 and base64-encoded raw bytes. Validation
replays offsets against those original responses and compares the entire scoped
inventory, not only a locally recomputed content hash. Legacy normalized page
caches without raw receipts cannot establish this proof.

Reuse of an existing local file (`iss_refresh._covers`), the staging barrier and
the inputs manifest all apply **one** rule, `lake/candle_verification.py`
`prove_candle_file`, to the same raw JSON document. That rule checks the
`iss-candles.v1` schema, the expected SECID and timeframe interval, the receipt
replay of the whole proven query scope and, for daily files, the session
reconciliation. A file that staging would reject is therefore never reused: it
is refetched instead of blocking every later refresh. When a refresh publishes a
mart, `build_mart` binds `publication_plan_sha256` into the manifest body before
hashing and `verify_mart`, so the verified bytes are the published bytes.

Reusable proofs must cover the required range and satisfy the existing
closed-period/cache-vintage rule. Unverified or extended windows are fetched
from their full required start, not just a recent watermark overlap. Incremental
proof composition is deliberately not assumed. Within the fetched scope, the
new source inventory replaces the old inventory; stale bars are not retained
merely because they used to exist. Rows outside that scope remain retained but
are not certified by the new proof. Global staging and candidate-publication
checks reject unverified required inventories while preserving the active
serving generation on failure.

The inputs manifest separates `status=usable` (at least two common observations
**inside the requested window**), `retrieval=verified|unverified`, and
`session_gaps=not_assessed`. New manifests do not call two observations
"complete". Old `complete` manifests remain readable for analysis. Standalone
mart rebuilds and existing calculations can use observation-usable legacy
inputs; this does not authorize their publication by explicit global refresh.

The provider does **not** fetch `/history/.../dates.json` or
`/.../candleborders.json` availability envelopes (#464). They are envelopes, not
an enumeration of sessions or missing bars, and nothing read them: they cannot
shorten a mandatory window, invent a weekday/hourly calendar, explain a funding
gap or exclude a required dataset. Capturing them cost two HTTP requests per
instrument per refresh plus base64 payload bloat. Legacy candle files that still
carry a `source_availability` key remain readable. The key is ignored and is
dropped when the file is next rewritten. Cross-source daily/session-gap
reconciliation stays the separate check below. No synthetic bars or zero
funding values are introduced by this contract.

### Daily source reconciliation

Global refresh additionally queries **board-specific** daily history with
`TRADEDATE`, `SECID`, `BOARDID`, `NUMTRADES`, `VOLUME`, and `SETTLEPRICE` for each
required daily inventory. A stable cursor total, advancing actual offsets,
identity, bounds and ordered unique dates are verified; short history pages do
not imply completion. Exact original history responses are retained as receipts
in `iss-daily-candle-sessions.v1` and replayed at reuse, staging and publication.

A missing candle on a published zero-trade day is recorded as `no_trade_days`,
without filling a price or dropping settlement/funding events. Null trade counts
remain explicitly `unknown_trade_count_days`, never zero. This is reconciliation
against the published source inventory, not independent proof of all exchange
sessions. Days absent from both source inventories are not invented as weekends,
holidays or expected trading days.

When history reports trades but the daily candle inventory has no bar, a fresh
single-day candle query distinguishes a retrieval discrepancy (the bar is now
returned) from a source contradiction (the source still returns no bar). Either
blocks publication; the former requires retrying the full range, not silently
patching the original receipt-bound inventory. Candles without matching published
history are retained and disclosed as source-calendar differences, not rejected
merely for lacking a same-calendar-day settlement row. Reports retain the
instrument/date detail.

New daily global publications require `session_gaps=compared_source_inventories`
in addition to usable observations and verified candle retrieval. The inputs
manifest assigns this label only when the candle file of **each** leg carries an
`iss-daily-candle-sessions.v1` proof whose query equals the candle query and covers
the window, whose retained history receipts replay byte-for-byte to the declared
cursor total, whose recomputed classification matches the stored one, and which
has no missing candle on a day with trades. Otherwise a daily entry is
`unverified`. The label therefore means agreement with the captured history
snapshot, re-proved from receipts at every check; unknown trade-count absences
remain explicit in that evidence, not asserted as no-trade days. Legacy datasets
are still usable for existing analysis but need this extra source verification
before a new global refresh can publish them. Hourly inventory remains
`not_assessed` for session reconciliation: calendar-date comparison against daily
TRADEDATE is prohibited. This policy does not introduce synthetic candles or make
positive turnover a prerequisite for held-position financing.


The first full-universe validation exposed the importance of this distinction:
MOEX publishes daily candles for 2025-08-16/17 on GLDRUBF, IMOEXF, SBERF and GAZPF,
while the corresponding board history has no rows for those civil dates. The
[official weekend-session launch notice](https://www.moex.com/n92862) says these
sessions belong to the following trading day and have no clearing/settlement at
the end of the weekend session. This is corroborating evidence, **not** a generic
weekday blacklist or a newly inferred mapping of candle timestamps to clearing
dates. The implementation compares complete original source inventories,
discloses unmatched dates through `candle_session_warnings`, and neither drops
those candles nor invents settlement/funding events. Business-calendar alignment
remains separate from retrieval completeness.

### Measured final refresh phases (#432)

The 88–99% range describes **ordered work stages**, not a prediction of wall-clock
completion. Staged validation reports completed/total windows (88–91%). Its receipt
replay cache lives only within that validation call over immutable parsed bytes:
shared files are replayed once, while every segment still checks its checksum,
identity, interval, query scope and common observations. Publication separately
checks the actual candidate; no validation token crosses generations.

Final events name active-generation integrity (92%), source/plan comparison (93%),
candidate preparation/validation (94%), candle conversion (96%), history conversion
(97%), candidate checksums (98%) and atomic activation (99%). The saved refresh
report includes `phase_timings_seconds`; parent-phase times include nested work and
must not be summed together. Timing events do not move UI progress backwards.

An unchanged fast path is permitted only after verifying the canonical active mart
manifest and every table hash, byte-comparing all staged files, and matching both
an exact publication-plan digest and the mart's source fingerprint. That fingerprint
hashes every non-mart w1 file, the effective legacy history sources (when not already
promoted), directory presence, LQDT lineage and optional RUONIA input, including
additions and removals. It uses no mtime-only shortcut. The fingerprint schema must
be bumped if converter semantics change without a corresponding mart schema change.
A missing fingerprint/plan (old generations), changed source/plan, or absent mart
requires the full candidate path. Corrupt active tables still fail closed. Candidate
construction checks the source fingerprint before/after conversion. The unchanged
path skips copying the generation, replaying already byte-bound publication input
validation and rebuilding Parquet; staged evidence and final table-integrity checks
remain mandatory. No promises are made about hourly trading-calendar equivalence.

See [ISS MOEX findings](iss-moex-findings.md) for source/date/funding pitfalls.
