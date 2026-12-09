# Performance optimization

Durable factual record of performance simplifications. Proof-specific durable reference (invariants, caches, `_fastcore`, worker pool, §8 benchmarks) restored in PR #531 at `packages/proof/docs/performance-optimization.md` (was deleted in `fe03e371`). what changed,
measured before/after, and code/doc volume delta. Live plans and bench
evidence per wave stay in GitHub Issues (#506 and sub-issues); this file
keeps only the compact, lasting description. Update the relevant section
after every wave (cite the closing commit SHA).

## #506 — Plain-double simplification of `_fastcore` and Python mirrors

**Status:** planned (owner decisions 2026-12-09, waves 1–6 as sub-issues of #506).
**Criterion:** user-facing numbers to 2 decimals (`annualized_excess_pp`,
RUB amounts); intermediate accuracy does not matter. Rounding divergences
acceptable if user-facing accuracy preserved. Optuna winner: near-equal
candidates acceptable within 0.01 tolerance. Full scope in phases.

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
| 1 Calendar z | `statistics`+dd → plain shifted two-pass | _pending_ | _pending_ | _pending_ |
| 2 Pair z | compensated `sum()`+dd/Neumaier → plain shifted two-pass | _pending_ | _pending_ | _pending_ |
| 3 Round2 | `exact_round2`+fallback → `rint(x*100)/100` unified | _pending_ | _pending_ | _pending_ |
| 4 TWR | `frexp(mant,exp)` → `twr_log` sum | _pending_ | _pending_ | _pending_ |
| 5 Flags | fingerprint fix; `-fno-math-errno`/assoc evaluated; `-ffast-math` rejected | _pending_ | _pending_ | _pending_ |
| 6 O(1) | sliding O(1) for minute TF, profile-gated (adopt/reject) | _pending_ | _pending_ | _pending_ |

### Reporting template (per wave, in closing issue comment + table above)

- Performance before/after: same machine/data/params, C + Python + full-pipeline share, bench commands.
- Volume: `git diff --stat`, `wc -l` on touched files, `size` on built `_fastcore` `.so` before/after.
- Parity: tiered tolerances (z 1e-9, `annualized_excess_pp` 0.005 pp new-vs-new, money 0.005 RUB, discrete exact), goldens/`run_id` diff summary.
