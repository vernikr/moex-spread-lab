# CI and fast test runs

Continuous integration runs on every push to `main`, on pull requests, weekly (Monday 04:17 UTC) and on manual dispatch (`.github/workflows/ci.yml`). It deploys nothing and never touches local market-data caches.

## Layout

- `scope` runs first. On `ubuntu-latest` with system `python3`, no `uv sync`: `scripts/change_scope.py` routes the PR/push diff (or `git diff base..head`) and emits `docs_only`, the `packages` test-leg list, `has_packages`, `run_tier2` and `perf_equivalence`, plus a printed reason per decision. `schedule`, `workflow_dispatch`, a missing/null base SHA and any router or git error resolve to full (all seven legs). Full logic lives in `scripts/change_scope.py` (stdlib only).
- `architecture-gate` (`ubuntu-latest`) always runs (`<2 s` script runtime). After syncing the locked workspace, `scripts/architecture_gate.py` checks the full package/import DAG, the no-legacy-shim rule for internal code/tests, built-in and synthetic strategy discovery, and `secret-scan --tracked-only`.
- `code-health` (`ubuntu-latest`, 5-minute timeout) always runs, in parallel with the test jobs so it adds `0 s` to critical-path CI wall time:
  - Always runs Tier 1 (`./scripts/check_health.sh`: `ruff check`, `ruff format --check`, `basedpyright` strict/baselined typecheck, `vulture`, `scripts/code_health_gate.py` LOC/token/cognitive/C/parity/exception ratchets, `scripts/architecture_gate.py`, and `scripts/check_dependencies.py`). The dependency check runs `deptry --known-first-party moex_spread_lab` over root `src/` and every `[tool.uv.workspace]` member (default `tests` exclusion: test-only imports stay under `test_architecture_dag.py` layer rules, while that DAG test also requires every direct production `moex_spread_lab.<domain>` import to be a direct `msl-<domain>` declaration rather than a transitive-only edge). `--changed` runs `deptry` when import lines or `pyproject.toml` / `uv.lock` / member `pyproject.toml` / `manifest.json` change.
  - Conditionally runs Tier 2 (`scripts/gen_compile_commands.py` + `clang-tidy` + `scripts/run_sanitized_pytest.py` under ASan + UBSan + LSan) whenever the `run_tier2` output of `scripts/change_scope.py` is true: changes to `_fastcore.c`, `_fastcore_loader.py`, `.clang-tidy`, sanitizer/parity scripts/tests, or `schedule` / `workflow_dispatch`.
- `package-tests` is a matrix over the legs selected by `scope` (`packages/<member>/tests` with `pytest -n auto --dist loadfile`, `--durations=15` artifact and **report-only line/branch coverage** — `--cov=moex_spread_lab`, no `fail-under`, because a threshold is a separate owner decision under #496: the terminal summary lands in the job log, totals are appended to the job summary, and the XML is uploaded as the `coverage-<member>` artifact). Reverse-dependency closure: `core -> all seven`, `data/accounting -> {self, strategies, proof, web}`, `strategies -> {self, proof, web}`, `proof -> {self, web}`, `web -> {web}`, `remote -> {remote}` — the table lives in `scripts/change_scope.py` and is pinned to the architecture gate's layer DAG by `packages/core/tests/test_change_scope.py`. Docs-only changes run **zero** package legs (the matrix is skipped, `ci-ok` stays green). Non-`.py` package files and new/deleted files run full legs without testmon deselection; unmatched paths (`pyproject.toml`, `uv.lock`, `.github/`, `config/`, `fixtures/`, root `tests/`, `scripts/`, root `src/`, ...) resolve to all seven legs.
- `perf-equivalence` runs `packages/proof/tests/test_perf_equivalence.py` separately so bit-for-bit numerical and hash parity remains a merge gate. It is skipped only for docs-only and web-only changes (scope decides), never otherwise.
- **One interpreter everywhere.** Since #503 every job runs the same pinned CPython from `.python-version` (3.15.x) with `requires-python = ">=3.15"`; the `py-compat` second-interpreter leg is removed together with its cold `duckdb`/`zstandard` sdist builds. History: that leg caught the 3.15 `RecursionError` recursion-probe failure in #495 and shipped `durations-pycompat` logs for runtime-drift comparison.
- `ci-ok` is the final always-running job (`if: always()`). It fails when any needed job failed or was cancelled; skipped jobs are fine. It gives one stable required-check name for branch protection.
- Every job except `scope` and `ci-ok` uses `astral-sh/setup-uv`, caches by `uv.lock`, and runs `uv sync --frozen`. Test jobs also fail if the C99 `_fastcore` extension cannot compile (there is no silent Python fallback in CI).
- `concurrency` cancels superseded runs on the same ref.
- Routing rules and the docs-only definition (`docs/**` plus root-level `*.md`; Markdown inside `packages/**` is not docs) live in `scripts/change_scope.py`; `packages/core/tests/test_change_scope.py` covers docs-only detection, package scoping, non-`.py` fallback, unknown-path -> full, and table drift. Routing is advisory only: the weekly scheduled run stays full as a backstop for routing mistakes. Markdown under `packages/*/docs/` is a module guide, so editing it routes to that package's legs, not to the docs-only profile.
- A docs-only change runs `scripts/docs_scan.py` on the changed files (whitespace, conflict markers, credential-shaped tokens). Link integrity is a separate, dependency-free command: `uv run python scripts/docs_scan.py --repo --links` resolves every relative link and anchor in `README.md`, `AGENTS.md`, `docs/**` and `packages/*/docs/**`; it is mandatory before moving or renaming a document and is pinned by `packages/core/tests/test_change_scope.py`. Preserved evidence (`docs/inputs/`, `docs/research/results/received/`, `docs/research/reuse/`) is reproduced as received and is excluded from link checking so it is never rewritten.

Pytest's `testpaths` includes only the seven package test directories. Root `tests/` contains shared synthetic fixture modules used by package and browser tests; it is importable through pytest's `pythonpath` but is not independently collected.

**Host capability: atomic directory exchange (issue #522).** Publication lands by swapping the whole `data/w1` generation in one `RENAME_EXCHANGE`/`RENAME_SWAP` call and fails closed on filesystems that refuse it (overlayfs, virtiofs/gRPC-FUSE, 9p, gVisor, NFS — common in Docker and agent sandboxes). Without handling, one unsupported host fails every test that calls `publish_inputs`/`publish_mart` (~90 tests plus setup errors) for a shared environment reason. The root pytest plugin `fs_exchange_shim.py` (wired through `addopts = [..., "-p", "fs_exchange_shim"]`; pytest 9 no longer reads `pytest_plugins` from `pyproject.toml`) probes the real exchange once on the test filesystem. On a capable host it changes nothing. On an incapable host it installs a three-rename fallback for the session and prints `fs exchange shim: fallback: host cannot RENAME_EXCHANGE directories` in the report header; `real exchange` means the shipped path ran unmodified. The refusal errno set comes from `config/fs-exchange-contract.json` via `core.fs_exchange`, so the shim covers only `EINVAL`/`ENOSYS`/`EOPNOTSUPP`/`EXDEV` and re-raises `EPERM`/`EACCES`. The fallback is not crash-atomic and says nothing about runtime publication on that host — the product still refuses to publish there. On a native Linux kernel whose workspace sits on `overlayfs`, pointing pytest at a kernel `tmpfs` (`--basetemp`) exercises `real exchange`; user-space sandbox kernels such as gVisor reject `RENAME_EXCHANGE` on `tmpfs` as well, so the fallback stays active there too.

## Other workflows

- `.github/workflows/code-health-weekly.yml` — scheduled weekly (Monday 04:30 UTC) and on manual dispatch. Runs Tier 1 + unconditional Tier 2 (`clang-tidy` + ASan/UBSan), `npx jscpd@4.0.5 --config .jscpd.json` (`<3.0%` duplication gate), and `repowise` behavioral indexing (`--no-prose --follow-renames`), then renders Top-10 Hotspots, Top Change-Coupled file pairs, Duplicate %, and Top-20 token-heaviest files/functions into `$GITHUB_STEP_SUMMARY` and a 14-day `code-health-digest` artifact with zero working-tree dirtiness.
- `.github/workflows/ci-macos.yml` — opt-in (manual dispatch, weekly Tuesday). Runs the architecture gate and full package-scoped test suite on `macos-latest` to catch clang/path drift; extra linters stay out of this workflow to keep it focused on platform drift (the repository is public since #456, so standard GitHub-hosted runner minutes are not billed).
- `.github/workflows/browser-smoke.yml` — manual dispatch and weekly Wednesday. Runs the architecture gate, installs Playwright Chromium, then runs every synthetic-data script in `packages/web/tests/browser/*_smoke.py`. Browser startup remains out of per-push CI.

## Local runs

```sh
uv sync --frozen
./scripts/check_health.sh                    # full Tier 1 gate
uv run python scripts/verify.py --profile quick     # changed-files lint/type/ratchet only
uv run python scripts/verify.py --profile affected  # docs-scan or router-scoped tests (advisory)
uv run python scripts/verify.py --profile full      # full gate + full suite
uv run python scripts/change_scope.py               # show the routing decision for the working tree
uv run python scripts/change_scope.py --format json
uv run python scripts/gen_compile_commands.py
uv run python scripts/run_sanitized_pytest.py -v packages/proof/tests/test_perf_equivalence.py
uv run pytest packages/proof/tests -q
uv run pytest -q -n auto --dist loadfile
```

`verify.py` composes the S0/S1 pieces instead of replacing them; every step appends one sanitized `msl.verification-record/1` line to `reports/perf/records.jsonl` (plan S0 measurement records). `./scripts/check_health.sh` is a thin wrapper over `scripts/check_health.py`. The `affected` profile is advisory: it labels its pytest leg `affected (advisory)`, runs the architecture gate and the always-run set (subprocess/CLI/`proof_pool` tests, plus `test_perf_equivalence.py`/`test_fastcore_parity.py` when `core`/`proof`/`accounting` changed) with testmon disabled, and never substitutes for the full gate before a push. Use `quick` for inner-loop feedback and `full` before pushing.

Use a package-specific path for focused work (for example `packages/strategies/tests`). The full suite uses the seven configured `testpaths`; no central duration file needs refreshing or committing. For the sequential reference path, run `uv run pytest -q`.

## Workstation `repowise` MCP setup

Workstation coding agents can query local structural/git-churn hotspots, change-coupled files, and blast radius without touching tracked repo files (`.repowise/` is gitignored):

```sh
uv tool install repowise   # on macOS x86_64 if tree-sitter-gdscript sdist lacks headers, pass CFLAGS="-I<tree-sitter-v0.22-src-include>"
REPOWISE_SKIP_EDITOR_SETUP=1 REPOWISE_NO_SAVE_KEY=1 \
  repowise init . --yes --no-prose --follow-renames \
  --no-editor-setup --no-hook --no-claude-md --no-agents --no-codex --no-onboarding
```

Register `repowise mcp ~/Downloads/projects/moex-spread-lab` (stdio MCP server; add `--tools core,+get_health` if desired) in user-scoped workstation agent configs (for example `claude mcp add --scope user moex-repowise -- repowise mcp ~/Downloads/projects/moex-spread-lab`, Codex `~/.codex/config.toml`, or user-level OpenCode config) so repository files stay clean. Refresh the index after refactors with `repowise update --index-only --no-agents`.

## On-demand structural probes (`deslop-please`, Tach)

Optional interface and import-seam probes for focused refactors (audit: #598). Neither tool is a CI gate: `scripts/architecture_gate.py`, `test_architecture_dag.py`, TD-1 budgets, and the magic-number gate remain authoritative. Never commit `tach.toml`, `.deslop-please.allow`, marker `__init__.py` files, or generated JSON/SARIF/IR/DOT snapshots; never run `tach show --web`, `tach upload`, blind `tach sync`, mass `--update-allow`, or mass `# tach-ignore`.

- **`deslop-please`** (pinned audit revision `18337978d886e819c96e540740fe81cf1ec11c1f`; build with Rust `1.95.0` via `cargo install --locked --git https://github.com/deterministic-machines/deslop-please --rev 18337978d886e819c96e540740fe81cf1ec11c1f deslop-please`): release `v0.2.0` ships Linux-musl `x86_64`/`aarch64` and macOS `arm64` binaries but lacks `time-in-test`, `--ignore`, and `--write-ir`/`--from-ir`. On this split PEP 420 workspace a raw run keys member definitions as `src.moex_spread_lab...` and undercounts cross-package field uses. For canonical `moex_spread_lab.*` resolution, use a disposable detached worktree only:
  ```sh
  TMP_BASE="$(mktemp -d)"; WT="$TMP_BASE/wt"
  git worktree add --detach "$WT" HEAD
  trap 'git worktree remove --force "$WT"; rmdir "$TMP_BASE"' EXIT
  python3 - "$WT" <<'PY'
  import pathlib, sys
  root = pathlib.Path(sys.argv[1])
  manifest = root / "pyproject.toml"
  text = manifest.read_text(encoding="utf-8")
  updated = text.replace('members = ["packages/*"]', 'members = [".", "packages/*"]', 1)
  assert updated != text, "workspace members declaration changed"
  manifest.write_text(updated, encoding="utf-8")
  for marker in root.glob("packages/*/src/moex_spread_lab"):
      (marker / "__init__.py").touch()
  PY
  (cd "$WT" && deslop-please --lang python --json)   # exit 1 = diagnostics present
  (cd "$WT" && deslop-please --lang ts --json)       # includes vendor/; filter vendor paths when reading
  ```
  Read `field-leak` as non-copy uses of a field when at least one sibling field is never touched outside its type, and treat `wide-directory` (`>15` entries) / `long-file` (`>2000` lines) against TD-1 and the no-mechanical-sharding rule rather than sharding flat package test suites. Test keys are `tests.<stem>` across all members and JS keys embed the checkout directory name, so key-based allowlists are not portable here.
- **Tach `0.35.3`** (`uvx --from tach==0.35.3 ...` or an untracked install in `.venv`, run with a temporary `tach.toml` in a disposable worktree): `tach check` enforces boundaries only **within one distribution root** (`src/processors/dependency.rs` drops imports whose resolved `pyproject.toml` package root differs), so cross-`msl-*` `depends_on`, `visibility`, and `forbid_circular_dependencies` entries are false-green at domain granularity; use it only for intra-package submodule spikes with rules derived from the canonical AST graph, never a second hand-edited domain DAG. `tach check-external` attributes every `moex_spread_lab.*` import to top-level `moex_spread_lab` and cannot prove individual `msl-*` subpackage edges; run it from the synced CPython `>=3.15` environment so stdlib `compression.zstd` is recognized, and reconcile third-party results with `deptry . --known-first-party moex_spread_lab` per package and `deptry src --known-first-party moex_spread_lab` at root. `tach map` also treats string literals with `>=2` dots that resolve to a module as edges (catches `-m` / `import_module` seams, can misattribute `spec_from_file_location` names) and emits unordered JSON lists — sort lists before comparing. Set `source_roots = ["src"]` explicitly (default `["."]` yields `src.*` keys) and fail on `Global` / `Configuration / ModuleNotFound` warnings, which still exit `0`. A parent's `depends_on` does not cover separately declared child modules, `[[interfaces]]` targeting an undeclared module silently no-op, and coarse domain modules cannot see intra-domain file cycles. In `0.35.3`, `check --exact --output json` exits before unused-dependency detection, and `layers` short-circuit `depends_on` / `cannot_depend_on` / unused detection unless `layers_explicit_depends_on = true`; prefer `check --output json` without `--exact` for machine-readable checks. `tach show --mermaid` renders declared `depends_on` rules only.

## Diagnostics

- `--durations=15` keeps slow tests visible in CI artifacts; the bit-for-bit equivalence suite remains isolated in its own job.
- The reference-equivalence tests honor `MOEX_PROOF_REFERENCE_EVAL=1` and `MOEX_PROOF_DISABLE_C=1`; use them to diagnose numeric drift, not as CI defaults.
- If xdist ever flakes, reproduce sequentially and file the ordering dependency as a bug; do not mask it by disabling `perf_equivalence`.
