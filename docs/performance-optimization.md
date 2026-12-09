# Performance optimization

Durable factual record of performance simplifications. Proof-specific durable reference (invariants, caches, `_fastcore`, worker pool, §8 benchmarks) restored in PR #531 at `packages/proof/docs/performance-optimization.md` (was deleted in `fe03e371`). Each wave documents what changed,
measured before/after, and code/doc volume delta. Live plans and bench
evidence per wave stay in GitHub Issues (#506 and sub-issues); this file
keeps only the compact, lasting description. Update the relevant section
after every wave (cite the closing commit SHA). Proof search uses Rustuna.

## #506 — Plain-double simplification of `_fastcore` and Python mirrors

**Status:** all six waves implemented (2026-12-09, PRs → #524–#529). Calendar z keeps the O(w) shifted two-pass: eligibility gaps break sliding contiguity.
**Criterion:** user-facing numbers to 2 decimals (`annualized_excess_pp`,
RUB amounts); intermediate accuracy does not matter. Rounding divergences
acceptable if user-facing accuracy is preserved. Search winner: near-equal
candidates remain acceptable within the existing 0.01 tolerance. Full scope in phases.

### Threshold-flip playbook (read this if parity tests fall)

Assume `|z|` within ~1e-15 of `entry_z`/`exit_z` does not occur on real
data. Epsilon-guard is NOT used: shifting the threshold by epsilon only
shifts the disagreement zone, it does not shrink it (both estimates can
still straddle the shifted threshold). If tests fall due to a flip:
(1) pin the shrunk Hypothesis example; (2) check `||z|-threshold| < 1e-9`;
(3) decide on the spot between epsilon-guard and exact recalc for
borderline windows only; (4) document case + decision in the issue
comment and here. Do not silently widen tolerance.

### Waves

| Wave | Change | Perf before → after | LOC/doc delta (`size`) | Goldens |
|---|---|---|---|---|
| 1 Calendar z (#524, 2026-12-09) | `statistics`+dd → plain shifted two-pass, identical op order in C and Python; entry-band levels keep `statistics` for now | C `calendar_sample_z` 1.68→0.21 / 1.75→0.17 / 6.95→0.72 ms (**~8–10×**); Python mirror 248.2→10.0 / 392.1→11.8 / 1564.1→47.5 ms (**~25–33×**) [^1] | `_fastcore.c` −5 lines, `engine.py` +9, parity test +33 (net production +2); `.so` 62 184→62 144 B | C↔Python **bit-exact** on all datasets; old-vs-new z drift ≤1.3e-14 (tier 1e-9); constant windows exactly `std==0` both sides; `NUMERIC_DIGEST` unchanged |
| 3 Round2 (#526, 2026-12-09) | `exact_round2`+`__round__` fallback → plain `rint(x*100)/100` (C) and one `round2` helper (Python mirror); tie divergences ≤0.01 ₽ accepted (owner p.1) | C `size_proof_metrics` 1.37→1.37 ms (equal on tie-free workload; dyadic-tie data no longer pays a Python-object call per rounding); Python helper 73–78→48–49 ms per 200k (**~1.5×**), 0 diffs on continuous data [^1] | `_fastcore.c` −18 lines (fallback/interned state/17 error branches gone, grep clean), `rounding.py` +23, 16 mirror sites replaced, `test_round2.py` +60, `CENT_SCALE` registered; `.so` 62 144→61 776 B | ledger/accepted payloads **identical** on tie-free bench; cohort `NUMERIC_DIGEST` unchanged; tie cases pinned in tests |
| 2 Pair z (#525, 2026-12-09) | compensated `sum()`+dd/Neumaier → plain shifted two-pass, divisor `n`; `dd_t`/`SlidingSum` deleted | C `compute_rolling_z` 0.82→0.55 / 4.43→2.84 / 1.74→1.71 ms (**~1.0–1.6×**); Python mirror 34.7→21.8 / 175.9→109.0 / 101.2→67.1 ms (**~1.5–1.6×**) [^1] | `_fastcore.c` −49 lines (dd gone, grep clean), `base.py` +10, test +24; `.so` unchanged 62 144 B | C↔Python **bit-exact** (previously differed 2.2e-16); constant windows `None` on C, fallback and vol-gaps paths; `NUMERIC_DIGEST` unchanged |
| 4 TWR log (#527, 2026-12-09) | `frexp` mant/exp accumulation + `round(mant,15)` → single `twr_log` natural-log sum; decay branch folds the floor exponent into the sum (`log g = log(above_factor) − x`) | Python `_twr_log_factor` 2.60→1.98 ms per 5000-bar deficit path (**1.31×**); C scalar trial 1.37→1.34 ms (−2%, TWR is a small share); `exp`/`floor`/`ln2` per-bar calls gone [^1] | `_fastcore.c` −1 line (scalar summary 13→12 fields), `evaluation.py` ±0 net, `sizing_fast.py` 13→12-field unpack, goldens re-recorded; `.so` 61 776→61 736 B | log-vs-frexp equivalence ≤5.7e-14 pp (tier 1e-9); cross-engine ULP drift reconciled by `round(log_factor, 15)` (fast-vs-reference byte-identity restored); `NUMERIC_DIGEST`/`LEGACY` re-recorded: only rank_score/utility/by_window_pp moved one 9dp step (+1e-9) from ~1e-13 pp |
| 5 Flags+FP (#528, 2026-12-09) | build fingerprint covers the exact flag list (stale `.so` after a flag-only change rebuilds — new test); `-fno-math-errno` adopted; `-fassociative-math`/`-freciprocal-math` and `-ffast-math`/`-ffinite-math-only` rejected by contract | pop z 2.99→2.43 ms (**−19%**), scalar sizing 1.22→1.07 ms (**−12%**), calendar z −1%; assoc would add −13..33% but changes 65–93% of z values [^1] | `_fastcore_loader.py` +20 (flag constants, fingerprint hashing), loader tests +57; `.so` 61 736→61 696 B | `-fno-math-errno` **bit-identical** on all workloads (z both paths, scalar ledger/accepted); NaN/Inf/zero-std suites green; assoc/symmetric speeds documented as rejected rationale |
| 6 O(1) minute-TF (#529, 2026-12-09) | **Adopted, profile-gated**: pair rolling z switches to O(1) sliding sums (segment anchor, recompute every 1024 slides) when `n·lookback ≥ 4e6` (`ROLLING_Z_O1_PRODUCT`); below the gate the shifted two-pass keeps small workloads bit-identical | pop z at minute scale: n=200k w=80 37.2→8.4 ms (**4.4×**), n=200k w=240 114.7→7.4 ms (**15×**), n=1M w=240 591.5→37.3 ms (**16×**); full-search z cost 406 s → ~90 s [^1] | `_fastcore.c` +40 (`rolling_z_slide_o1`), `fast_scan.py` +53 (`_rolling_z_o1`), constants +2, C-constant pin +1; `.so` 61 696→61 736 B | C↔Python **bit-exact** at O(1) scale; O(1)-vs-two-pass error ≤1.0e-13 z-units, **0 threshold flips on 1M bars**; constant windows exactly `std==0`; golden cohorts below the gate → digests unchanged |

[^1]: Benches: gcc 14.2, `-O3 -ffp-contract=off`, min of 5 reps, fixed seeded data across before/after (`bench/bench_wave1.py`, `bench/bench_wave2.py` in the agent workspace). Wave 1: n×w = 2000×60, 5000×20, 20000×20, ~0.2% ineligible bars. Wave 2: n×lb = 10000×20, 50000×20, 10000×80, `delay=1`.
| 2 Pair z | compensated `sum()`+dd/Neumaier → plain shifted two-pass | _pending_ | _pending_ | _pending_ |
| 3 Round2 | `exact_round2`+fallback → `rint(x*100)/100` unified | _pending_ | _pending_ | _pending_ |
| 4 TWR | `frexp(mant,exp)` → `twr_log` sum | _pending_ | _pending_ | _pending_ |
| 5 Flags | fingerprint fix; `-fno-math-errno`/assoc evaluated; `-ffast-math` rejected | _pending_ | _pending_ | _pending_ |
| 6 O(1) | sliding O(1) for minute TF, profile-gated (adopt/reject) | _pending_ | _pending_ | _pending_ |

### Reporting template (per wave, in closing issue comment + table above)

- Performance before/after: same machine/data/params, C + Python + full-pipeline share, bench commands.
- Volume: `git diff --stat`, `wc -l` on touched files, `size` on built `_fastcore` `.so` before/after.
- Parity: tiered tolerances (z 1e-9, `annualized_excess_pp` 0.005 pp new-vs-new, money 0.005 RUB, discrete exact), goldens/`run_id` diff summary.
