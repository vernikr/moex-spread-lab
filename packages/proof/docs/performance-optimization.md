# Performance optimization blueprint (`moex-spread-lab`)

A durable engineering reference for the performance architecture of the proof
workbench: parameter search (`Optuna TPESampler`), plateau robustness probing,
and historical window/period tables across strategy universes. It describes the
architecture as it exists, in the form of a blueprint: a similar replay/optimizer
workload can adopt the same design from scratch. Live status and dated reports
stay in GitHub Issues and Project #2, never here.

## 1. Accuracy contract

The single-threaded reference path (`MOEX_PROOF_REFERENCE_EVAL=1`,
`MOEX_PROOF_DISABLE_C=1`, `MOEX_PROOF_WORKERS=1`) is the definition of correct.
Every fast path — caches, native kernel, worker pool, streaming — must reproduce
it. The merge gate is bit-for-bit equality of canonical JSON responses, including
`run_id` and byte-exact digest goldens.

Two accuracy tiers govern how much exactness machinery each quantity needs:

- **Strict tier (default).** Anything hashed, gated, or compared in tests:
  bit-for-bit.
- **Display tier.** Quantities shown to the user (percentage points, money):
  accuracy to the displayed decimal places (2); intermediate values may drift
  within that envelope. Relax per quantity, never per pipeline.

Decision thresholds (`entry_z`, `exit_z`) keep exact semantics. Near-threshold
disagreement is assumed not to occur in real data; epsilon guards are not used —
shifting a threshold only moves the disagreement zone. If a parity test catches a
flip: pin the shrunk example, check the margin, resolve explicitly (epsilon or
exact recalculation for borderline windows), document the case; never widen a
tolerance silently.

Floating-point discipline: IEEE-754 `double` only; compile with
`-ffp-contract=off`; never use fast-math flags (reassociation breaks compensated
and double-double summation; FTZ/DAZ is process-wide); divide instead of
multiplying by reciprocals; match the host algorithm wherever parity is required
(compensated Neumaier summation, `statistics`-compatible mean/stdev); one unified
rounding function — round-half-even at the display unit, with NaN/Inf guards and
`-0.0` preservation.

## 2. Fingerprint caching layers

Principle: never read or parse the same artifact twice, and make every cache
invalidate instantly on in-place edits — key by
`(resolved_path, st_mtime_ns, st_size)`; verified sealed tables by
`(st_ino, st_size, st_mtime_ns, st_ctime_ns)`; derived snapshots by content hash.

Layers, coarse to fine:

- Parsed-JSON LRU with SHA-256 digests (capacity tunable) shared by analytics,
  validation and proof modules; immutable JSON snapshot cache with telemetry.
- Per-asset lazy EOD histories and hourly candles keyed by file fingerprints —
  pool workers load only the assets in their shard, not the whole universe.
- Window-scoped derived data built once per window and reused across all trials:
  cutoff slices, flags, benchmark marks, metadata; z-score arrays keyed by
  `(series, lookback, delay)` so threshold sweeps never recompute z; prefix sums
  of signal eligibility.
- Browser-side caching of computed window reads.

Offline and test modes block network fetches at the loader level; a cache miss
fails loudly instead of silently refetching.

## 3. Metrics-only fast path

The full response — chart series, entry levels, notes, presentation trade
journal, `run_id` — is built only on final render or a direct replay call. During
training trials and plateau probing the whole pipeline runs metrics-only: skip
non-finite cleaning, notes, relative series, JSON serialization, `deepcopy` and
per-day dictionaries; return compact tuples of scalars plus trade index
intervals; strictly finalize everything the objective metric depends on. Scans
are finite automata over precomputed z arrays.

## 4. Native C99 kernel

Dense numeric loops live in a single-file C99 extension (`_fastcore`) with no
external build dependencies. The loader compiles lazily on first import under a
lock with atomic file replacement, falls back transparently to the pure-Python
mirror when no compiler or headers exist or the disable flag is set, and supports
a sanitizer build mode for ASan/UBSan runs.

- Interface: zero-copy buffer-protocol columns (typed arrays) prepared once per
  window — no per-trial unpacking of Python objects; a scalar-only mode returns
  tuples without allocating per-day ledger dictionaries.
- Contents: population rolling z with compensated summation; calendar sample and
  scan engines using double-double arithmetic (106-bit `two_sum`/`two_prod`,
  `fma`-based, Newton refinement) matching host `statistics` to 0 ULP; the signal
  automaton; a sizing pass with exact cents rounding (fast floor path away from
  tie boundaries, host round-half-even inside the tie band, `copysign` for
  `-0.0`); a recursive NaN/Inf cleaner preserving `-0.0`.
- Scale-up options, adopted only with a measured error bound far below decision
  margins and gated by a profile: O(1) sliding running sums for long windows
  (bounded drift vs per-window recomputation); log-space TWR aggregation
  (`log1p`) where annualized-percentage accuracy, not bit-exactness, is the
  criterion.

## 5. Worker pool

Batch work (cohort search, plateau probing, window tables) runs on a long-lived
`spawn` pool of single-worker executors with explicit shard addressing.
Activation thresholds (minimum window count and bar total, env override, forced
mode) keep small workloads sequential. Worker caps are platform-aware (macOS:
`min(6, cpu/2)` to avoid hyper-thread contention; otherwise `min(8, cpu)`).

Windows are balanced across shards greedily by longest-processing-time using
cached manifest/file sizes and stay pinned (sticky sharding) for the cohort's
lifetime; cohort objects are built once per worker and reused by every phase.
Candidate evaluation uses adaptive one-roundtrip fan-out; on the first failure it
switches to two-phase canary probing (smallest failing window first) so the
canonical minimal-index failure reason is guaranteed, then returns to fan-out
automatically. Cancellation is cooperative (short poll interval), with cleanup in
`finally`, release and close hooks including `atexit`, and automatic
single-thread fallback when test doubles replace components.

## 6. Streaming feedback and client caching

Progress endpoints stream NDJSON behind an opt-in header, byte-compatible with
the JSON response for regular clients. The UI keeps independent request channels
per concern, aborts stale requests, filters responses by settings keys and
request versions, and caches computed window reads in the browser.

## 7. Verification and measurement gates

The equivalence suite is tiered: a fast default canary with a handful of
end-to-end cases, plus full-resolution tiers behind a slow marker — pair cohort,
spawn-pool bit-for-bit and cancellation recovery, streaming parity, C-kernel
parity. A meta-test pins the tier split so cases cannot silently drop, duplicate,
or escape the slow profile. Around it: fixture contracts, byte-exact and digest
goldens, exception-type parity through property-based tests, sanitizer builds,
bounds tests.

Every optimization change reports in the same shape: performance before/after on
the same machine, data and parameters (kernel, Python fallback, full-pipeline
share, bench commands); volume delta (`git diff --stat`, line counts, built
`.so` size); parity outcome (tier, digest/`run_id` diff). Published benchmark
tables are machine-tagged historical baselines, not live guarantees.

## 8. Adoption order

For a new project of this class, build in this order — each step gated by the
equivalence suite and a before/after report:

1. Single-threaded reference path and the equivalence gate; nothing optimizes
   before it exists.
2. Fingerprint caches — I/O is the first multiplier.
3. Metrics-only fast path — the objective loop is the second.
4. Native kernel for measured hot loops only; mirror-first, port after profiling.
5. Worker pool with canonical failure semantics.
6. Streaming and client caching.
