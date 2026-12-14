"""Canonical numeric constants for moex-spread-lab.

Every tunable parameter, threshold, limit, timeout, rate, page size and scale
lives here — never as an inline literal in source. This is the single source of
truth described in issue #401, with the de-duplication follow-up tracked in
sub-issue #402.

Naming: ``UPPER_SNAKE`` constants, grouped by topic (section banners below).
Each entry carries a ``why:`` comment written in business language: what the
number is accountable for and, where knowable, where its value came from and
why. It must not reference code artifacts (no "function X", "module Y").

The per-domain migration is complete: callers import these names directly, and
any literal still tolerated elsewhere is listed in ``scripts/.magic_baseline.json``,
which may only shrink.
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# Shared units & calendar time — genuinely derived quantities (documented)
# ---------------------------------------------------------------------------
# 365 and 86 400 are NOT declared here: they are permanent entries of the gate's
# non-magic allowlist (scripts/check_magic_numbers.py), because "a year has 365 days"
# and "a day has 86 400 seconds" need no owner and no rationale — the literal reads
# as the unit itself (`days / 365`, `total_seconds() / 86_400`). Declaring a constant
# for them produced six names with zero references (issue #402, slice A).
QUARTER_TRADING_DAYS = 91  # why: one quarter measured in calendar days (365 / 4, rounded); horizon over which ruonia carry is annualised and dividends are attributed to a quarterly expiry.
PERCENT_SCALE = 100  # why: one whole expressed in percentage points; converts a same-row ratio into its percent display value.
CENT_SCALE = 100  # why: one rouble expressed in kopecks; the 2-decimal display unit every money rounding in accounting and the C sizing kernel targets.
ROLLING_Z_O1_PRODUCT = 4_000_000  # why: n*lookback product above which the rolling-z kernel switches from the O(w) shifted two-pass to the O(1) sliding sums with periodic recompute; keeps small/1d workloads bit-identical while bounding minute-timeframe search cost.
ROLLING_Z_RECOMPUTE_PERIOD = 1024  # why: sliding z re-derives its sums from scratch every this many window slides, bounding the running-sum drift (measured <1e-11 in z units) far below the 1e-9 z parity tier.

# ---------------------------------------------------------------------------
# Core — research settings, identity, grid math (shared single source)
# ---------------------------------------------------------------------------
UNIT_SPREADS = 1  # why: calendar trades are accounted per one spread; sizing scales each trade to its own count.
MAX_RESEARCH_CAPITAL_RUB = 1_000_000_000.0  # why: ceiling on research-mode initial capital; above this the backtest no longer represents the small-account pilot.
MIN_RESEARCH_CAPITAL_RUB = 0.01  # why: floor on research capital input (one kopeck); smaller is a data-entry error, not a real allocation.
MAX_VALIDATION_PERCENT = 50  # why: maximum share of history kept for out-of-sample validation; bounds how much a search may withhold from training.
DEFAULT_VALIDATION_PERCENT = 0  # why: default validation share is zero — train and evaluate on the full window unless the user opts in.
DEFAULT_RANDOM_SEED = 0  # why: seed 0 means draw a fresh random seed every run; any other value makes all random choices reproducible.
MAX_RANDOM_SEED = (
    2_147_483_647  # why: largest signed 32-bit int; bounds the seed range for reproducible runs.
)
GRID_SNAP_EPSILON = 1e-9  # why: tolerance for treating a grid step as an integer multiple; below this a value is considered on-grid.
EXPANDING_WINDOW_SENTINEL = 0  # why: a zero history window means use eligible observations strictly before the signal bar, not an empty sample.
MIN_EXPANDING_Z_HISTORY = 2  # why: two prior observations are the minimum history for estimating a variance; shorter or zero-variance samples cannot emit a z-score.
DEFAULT_MEAN_REVERSION_WINDOW = 20  # why: the pair mean-reversion reference uses twenty observations, about one trading month; both pair and calendar variants start from this same window.
MEAN_REVERSION_WINDOW_MAX = 80  # why: upper search bound established by the pair mean-reversion reference; both variants explore the same finite window domain.
MEAN_REVERSION_WINDOW_STEP = 1  # why: rolling history windows are counted in whole observations, so adjacent candidates differ by one bar.
DEFAULT_MEAN_REVERSION_ENTRY_Z = 2.0  # why: the pair mean-reversion reference enters at two standard deviations; both variants use the same starting threshold.
MEAN_REVERSION_ENTRY_Z_MIN = 0.5  # why: the entry search starts at half a standard deviation, retaining the pair strategy's established lower bound for both variants.
MEAN_REVERSION_ENTRY_Z_MAX = 5.0  # why: five standard deviations is the established upper entry-search bound for the pair strategy and its calendar counterpart.
MEAN_REVERSION_ENTRY_Z_STEP = 0.1  # why: entry thresholds use tenth-standard-deviation increments, matching the pair strategy's established search grid.
DEFAULT_MEAN_REVERSION_EXIT_Z = 0.5  # why: the pair mean-reversion reference exits inside half a standard deviation; both variants use this same starting threshold.
EXIT_Z_MIN = -4.0  # why: the signed mean-reversion exit threshold is bounded at four standard deviations in either direction.
EXIT_Z_MAX = 4.0  # why: the signed mean-reversion exit threshold is bounded at four standard deviations in either direction.
EXIT_Z_STEP = 0.1  # why: exit thresholds use tenth-standard-deviation increments, matching the existing strategy search grid.
EXIT_Z_ZERO = 0.0  # why: zero is the directional mean-crossing level for an exit that waits for the z-score to reach or pass the mean.
W0_ID_HASH_PREFIX_BYTES = 16  # why: number of leading hex characters (8 bytes, 64 bits) of the identity hash kept as the short run id; long enough to avoid collisions, short enough to read.
FASTCORE_STDERR_TAIL_CHARS = 500  # why: characters of compiler stderr kept when a native _fastcore build fails; enough to see the real error without flooding logs.
DEFAULT_FAR_POINT_VALUE_RUB = 1.0  # why: default far-leg point value (rub per point) when the instrument provides none; 1.0 keeps notional math in rub per point.

# ---------------------------------------------------------------------------
# Accounting — risk, margin stress, capital (versioned judgment, not safety)
# ---------------------------------------------------------------------------
DEFAULT_INITIAL_CAPITAL_RUB = 30_000.0  # why: starting paper capital for a single spread pilot; small enough to cap first-loss exposure while still producing a meaningful P&L signal.
LIQUIDITY_VOLUME_FLOOR_CONTRACTS = 1  # why: issue #602 log score floors a zero pair volume at one contract so ln(r_t / r_min) stays finite; one contract is the smallest tradable quantity.
DEFAULT_KEY_RATE = 0.14  # why: proxy risk-free / key rate used to discount collateral and size against funding cost; placeholder until broker terms are evidenced.
EBS_UNDERCOVERED_MARGIN_RATE_ADDON = 0.02  # why: the undercovered EBS margin charge models the key rate plus two percentage points; this baseline research assumption is not an evidenced broker term.
MAX_KEY_RATE_FRACTION = 0.5  # why: reject rates at or above 50% as likely percentage-format input instead of a fraction such as 0.14.

# ---------------------------------------------------------------------------
# Accounting — costs & margin rate (broker terms; unverified until evidenced)
# ---------------------------------------------------------------------------
MARGIN_RATE = 0.10  # why: owner-approved temporary margin model — a constant 10% of the larger absolute leg notional, applied to every pair instead of exchange or broker initial margin; replaced only when evidenced margin methods are approved.
DEFAULT_SLIPPAGE_TICKS = 1.0  # why: assumed execution slippage in ticks for a liquid front contract when no measured value exists.
MAX_SLIPPAGE_TICKS = 10  # why: upper sanity bound on per-leg slippage input; beyond this the user-supplied figure is treated as a data error.

# ---------------------------------------------------------------------------
# Accounting — costs & sizing (broker terms; unverified until evidenced)
# ---------------------------------------------------------------------------
# VTB taker commission as a fraction of notional per side, by asset group, per the
# MOEX A-09 tariff (TARIFF_SOURCE). The VTB derivatives broker fee follows the dated
# schedule below (#472); a trade date outside every evidenced segment fails closed.
VTB_DERIVATIVES_ZERO_FEE_TILL = "2026-12-31"  # why: VTB Appendix 9 (2026-07-31) item 3.2: 0 RUB per contract through this date inclusive.
VTB_DERIVATIVES_FEE_FROM = "2027-01-01"  # why: VTB Appendix 9 (2026-07-31) item 3.2: the per-contract fee starts on this date.
VTB_DERIVATIVES_FEE_RUB = 1.0  # why: VTB Appendix 9 (2026-07-31) item 3.2: RUB 1 per contract per trade for individual clients from 2027-01-01.
TAKER_RATE_CURRENCY = 0.00462  # why: taker commission, currency futures (% of notional per side).
TAKER_RATE_INTEREST = 0.01650  # why: taker commission, interest-rate futures.
TAKER_RATE_STOCK = 0.01980  # why: taker commission, stock futures.
TAKER_RATE_INDEX = 0.00660  # why: taker commission, index futures.
TAKER_RATE_COMMODITY = 0.01320  # why: taker commission, commodity futures.
TAKER_RATE_PERPETUAL_STOCK = 0.03000  # why: taker commission, perpetual stock futures.
TAKER_RATE_DIGITAL = 0.04000  # why: taker commission, digital-asset futures.
TAKER_RATE_PERCENT_DENOMINATOR = (
    100  # why: the commission table is in percent of notional, so divide by 100 to get a fraction.
)
DATE_ISO_LEN = (
    10  # why: length of an ISO YYYY-MM-DD date string; used to slice timestamps down to the day.
)
ALLOCATION_EPSILON = 1e-9  # why: slack in the integer contract-size solver so a value just within budget is not rejected by float error.
SHORTFALL_TOLERANCE = 1e-7  # why: balances below one ten-millionth of a rouble are float noise from the daily cash walk, not an unfunded-account event; this keeps the account shortfall boundary consistent.
SIZING_QUANTITY_CEILING = 1_000_000  # why: hard ceiling for the contract-size solver search; a size above this can never be executable, and the bound keeps an extreme budget-to-margin ratio from running an unbounded search or overflowing a platform integer.

# Entry volume cap — the share of the entry candle's reference volume that a single entry may
# consume. The reference volume is max(native spread volume, min(near/far leg volume)); the
# cap is a quantity constraint layered on top of the capital-affordability solver.
DEFAULT_ENTRY_VOLUME_CAP_PERCENT = 5.0  # why: default share of the entry candle's reference volume a single entry may consume; 5% keeps a single fill a small fraction of the bar so it does not move the spread against itself.
MIN_ENTRY_VOLUME_CAP_PERCENT = 0.0  # why: 0% permits no entry quantity under the fail-closed participation formula; an unlimited mode must be explicit rather than overloading zero.
MAX_ENTRY_VOLUME_CAP_PERCENT = 100.0  # why: a cap above 100% would permit consuming more than the candle's entire reference volume, which is physically impossible; the bound catches mis-input.
MAX_OPEN_TRADES = 64  # why: hard ceiling on concurrently open trades per account window; bounds memory and the per-bar exit/mark loop while leaving ample room for stacked entries across strategies.

# ---------------------------------------------------------------------------
# Strategies — calendar / pair intent boundaries
# ---------------------------------------------------------------------------
EXIT_BUFFER_DAYS = 2  # why: calendar days kept as a buffer before a contract's last trading day when exiting; avoids illiquid expiry.
MIN_H1_CALENDAR_OBSERVATIONS = 22  # why: minimum 1h observations a calendar spread needs before its edge is trusted; below this the estimate is unstable.
DIVIDEND_SHARES_PER_CONTRACT = 100  # why: shares per contract used in dividend accrual for the ruonia carry model; instrument convention.
MAX_GAP = 3  # why: longest run of consecutive perpetual clearing sessions without a published funding rate that may be filled with the midpoint of its two neighbours; four or more missing sessions stay unresolved.
CARRY_BENCHMARK_CACHE_CAP = 64  # why: how many LQDT benchmark series the funding-carry engine keeps hashed in memory; the pilot reads one series per cash-leg benchmark, so 64 covers a full session's rotation.
REFERENCE_ROUND_TRIP_COST = (
    4 * 5.5 + 2 * 2.0
)  # why: reference round-trip cost (bps-equivalent): 4 legs at 5.5 commission each plus 2 entry/exit crossings at 2.0; baseline for the screener cost gate.

# ---------------------------------------------------------------------------
# Data — ISS HTTP fetch (timeouts/delays/page sizes; duplicated across call sites)
# ---------------------------------------------------------------------------
ISS_TIMEOUT_S = 20.0  # why: per-request timeout for a normal ISS endpoint; long enough for a heavy history pull, short enough to fail fast and retry.
ISS_SLOW_TIMEOUT_S = 30.0  # why: timeout for the slowest ISS endpoints (candles/history); they aggregate more data than reference calls.
ISS_DELAY_S = 0.1  # why: minimum pause between ISS requests to stay under the public API rate limit without throttling ourselves.
ISS_BACKOFF_BASE_S = 0.25  # why: base sleep before a retry; grows with attempt count to back off politely under load.
ISS_CANDLE_PAGE_SIZE = 500  # why: rows ISS returns per candle-history page; the endpoint's practical max before it truncates.
ISS_HISTORY_PAGE_SIZE = 100  # why: rows ISS returns per reference/history page; smaller than candles because each row is wider.
RUSFAR_PAGE_SIZE = 500  # why: rows the RUONIA/RUSFAR reference endpoint returns per page; its practical max before truncation.
ISS_BACKOFF_CAP_S = 2.0  # why: ceiling on the ISS retry backoff so a stuck endpoint can never sleep for an unbounded time.
HTTP_CACHE_ENTRIES = 4096  # why: in-memory cap for de-duplicated JSON responses; bounds memory while covering a working set of recent pulls.
HTTP_STATUS_UNAUTHORIZED = 401  # why: HTTP authentication is not supplied to the public ISS API; this response is a permanent source refusal.
HTTP_STATUS_FORBIDDEN = (
    403  # why: a public ISS endpoint denied the request; do not retry as a transient outage.
)
HTTP_STATUS_NOT_FOUND = (
    404  # why: ISS has no resource for the requested instrument/query; classify as not existing.
)
HTTP_STATUS_CLIENT_TIMEOUT = (
    408  # why: an HTTP request timeout may clear on retry, unlike other permanent client errors.
)
HTTP_STATUS_TOO_EARLY = (
    425  # why: the endpoint temporarily refuses an early request; retry after the standard backoff.
)
HTTP_STATUS_RATE_LIMITED = (
    429  # why: ISS rate limiting is transient; retry under the bounded backoff policy.
)
HTTP_STATUS_SERVER_ERROR_MIN = 500  # why: the first HTTP status in the server-error class; transient source failures may be retried.
HTTP_STATUS_SERVER_ERROR_MAX = (
    599  # why: the last HTTP status in the server-error class used by the transient retry policy.
)
READ_CHUNK_BYTES = (
    1024 * 1024
)  # why: 1 MiB stream read granularity for archives/exports; balances syscall count against memory.

# ---------------------------------------------------------------------------
# Data — retention & compression
# ---------------------------------------------------------------------------
# Refresh pipeline stage milestones — the percentage a stage CLAIMS when it starts.
# They are not elapsed-time measurements: the pipeline jumps from "downloading" (10..85)
# straight to a fixed milestone so the bar never runs backwards while contracts load or
# the staged set is validated. Tunable only in the sense that re-ordering the pipeline
# forces re-numbering; they carry no business meaning beyond monotonicity.
REFRESH_PCT_REQUIRED_READY = 5  # why: the mandatory-set check is the first real step; it claims 5% so the bar leaves zero visibly.
REFRESH_PCT_CONTRACTS = 86  # why: contract specs load after data pulls are done; 86% sits just above the 10..85 download band.
REFRESH_PCT_VALIDATING = 88  # why: staged window validation begins after intake; subsequent events count windows, not wall-clock time.
REFRESH_PCT_APPLYING = 92  # why: active-generation integrity starts the final publication stages; this is not a wall-clock estimate.
REFRESH_DOWNLOAD_PCT_START = 10  # why: downloading starts at 10% (some of the bar is spent before the first request returns).
REFRESH_DOWNLOAD_PCT_SPAN = 75  # why: downloading owns 10..85 of the bar; the remaining 15% belongs to contracts, validation and apply.

ZSTD_LEVEL = 19  # why: zstd compression level for cold archives; high enough for meaningful size reduction without the long compress time of levels 20+.
PARQUET_ZSTD_LEVEL = 3  # why: measured on a 100,000-row bar fixture with PyArrow 26.0.1; preserves compact files while improving write time and peak memory versus default settings.

# ---------------------------------------------------------------------------
# Data — lake retention & stores
# ---------------------------------------------------------------------------
RAW_TTL_DAYS = 30  # why: how long raw ISS pulls are kept before refresh; covers a full month of re-derivation without re-hitting the network.
DIGEST_RACY_WINDOW_NS = 2_000_000_000  # why: file timestamps tick coarsely (ms to 1 s by filesystem); a file changed this recently may change again without a visible stat difference, so its hash is not memoized.
SHA_CACHE_CAP = 4096  # why: in-memory cache of content hashes for change detection; bounds memory across a refresh run.
MARKET_STORE_CACHE_CAP = 128  # why: per-store LRU cap for hot series; keeps the working set small while covering active contracts.

# ---------------------------------------------------------------------------
# Web / remote — server, dispatch, workstation bridge
# ---------------------------------------------------------------------------
DISPATCH_MAX_BODY = (
    192 * 1024
)  # why: max request body the loopback server accepts; bounds memory and rejects pathological payloads.
DISPATCH_SMALL_BODY = (
    8192  # why: threshold below which a request body is handled inline rather than streamed.
)
GZIP_MIN_BYTES = 1024  # why: minimum response size worth gzip-compressing; below this the CPU cost outweighs the saving.
STATIC_MEMO_CAP = 64  # why: number of static assets memoized for serving; covers the UI's file set without growth.
WORKSTATION_PORT = 8765  # why: loopback port of the local screener HTTP daemon (the UI, workstation service and benchmark probe all reach it here); chosen to avoid common reserved ranges.
READINESS_TIMEOUT_S = 60.0  # why: how long to wait for the remote workstation to report ready before giving up a sync.
READINESS_INTERVAL_S = 0.25  # why: poll interval while waiting for workstation readiness; responsive without busy-spinning.
HEALTH_GIT_TTL_S = 2.0  # why: /api/dev/health is polled; HEAD and the dirty flag change only on human git actions, so a two-second view spares a git fork per poll.
DEV_PROBE_RSS_JOIN_S = 3  # why: bound on joining the /api/dev/probe RSS sampler before reporting it unstopped; a `ps` poll normally finishes in milliseconds, while a stuck fork must not hang loopback diagnostics.
REQUEST_LOCK_POLL_INTERVAL_S = 0.15  # why: time between cancellation checks while a proof request waits for its shared lock; responsive to a disconnected client without continuously waking a request thread.

# ---------------------------------------------------------------------------
# Strategies — perpetual-futures execution payments (documented MOEX terms)
# ---------------------------------------------------------------------------
PERPETUAL_EXECUTION_PAYMENT_RATE = 0.03  # why: MOEX charges 3% for executing a perpetual-futures position inside the assignment window (notice n89495, quoted in docs/development/point-in-time-evidence-audit.md); a documented exchange term, not a tunable, and the model adds it only when the window is observable.

# ---------------------------------------------------------------------------
# Proof — search, replay, landscape (stability/seed judgment)
# ---------------------------------------------------------------------------
PROOF_SEED = 41  # why: fixed RNG seed for reproducible proof searches; same inputs must yield the same result across runs.
PROOF_TRIALS = 40  # why: stability trials per candidate spread; enough to estimate a robust edge without unbounded compute.
PROOF_MIN_SESSIONS = 24  # why: minimum trading sessions a candidate must survive so a backtested edge isn't an artifact of one lucky week (~one month).
TRIALS_PER_STRATEGY = 80  # why: search trials budget per strategy axis; balances breadth of the sweep against wall-clock cost.
MIN_POOL_WINDOWS = 3  # why: fewest windows a pool must contain to be worth evaluating; fewer is statistically noise.
MIN_POOL_BARS = 1500  # why: minimum bars in a pool before its statistics are trusted; guards against thin-history false positives.
POLL_INTERVAL_S = (
    0.05  # why: internal poll cadence during a proof run; responsive without starving the worker.
)
MAX_WINDOW_REQUESTS = (
    128  # why: cap on concurrent window requests in one proof batch; bounds fan-out and memory.
)
MAX_TARGETS = 1024  # why: cap on candidate targets evaluated per cohort; keeps a search tractable.
LANDSCAPE_GREEN = 70  # why: score threshold above which a candidate is shown green (promising) in the landscape view.
LANDSCAPE_AMBER = (
    40  # why: score threshold above which a candidate is shown amber (watch); below this it is red.
)
PROOF_CACHE_MAX_ENTRIES = 10_000  # why: max cached proof results; covers recent searches while bounding on-disk/index size.

REFRESH_PCT_COMPARE = (
    93  # why: source and plan comparison follows active-generation integrity at 92%.
)
REFRESH_PCT_PREPARE = 94  # why: candidate preparation is a distinct stage before conversion.
REFRESH_PCT_MART_CANDLES = (
    96  # why: candle conversion follows candidate validation; percentages denote ordered phases.
)
REFRESH_PCT_MART_HISTORY = (
    97  # why: history conversion follows candle conversion and reports each source folder.
)
REFRESH_PCT_VERIFY_MART = 98  # why: verify candidate table checksums before activation.
REFRESH_PCT_ACTIVATE = (
    99  # why: atomic activation is the last operation before the completed report.
)

MAX_OPTUNA_TRIALS = 10000  # why: bound user-configured per-strategy search work to prevent accidental unbounded requests.

DEFAULT_OPTUNA_STARTUP_TRIALS = (
    10  # why: standard TPE random warmup, counted within the configured total trial budget.
)

# Filesystem exchange contract (issue #522): the capability probe and the test-side
# fallback read one policy so the runtime answer and the test answer cannot drift.
FS_EXCHANGE_POLICY_PATH = "config/fs-exchange-contract.json"  # why: one shared policy file names the exchange syscalls per platform and the errnos that mean "this filesystem cannot exchange"; the runtime probe and the test shim read it so they cannot disagree about what the host supports.
CORE_REPO_ROOT_LEVELS = 5  # why: directory depth from the core package to the repository root (packages/core/src/moex_spread_lab/core); policy and config lookups anchor there instead of assuming an install location.
