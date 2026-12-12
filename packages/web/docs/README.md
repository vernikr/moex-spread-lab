# `msl-web` — execution-proof transport and UI

Layer 4 provides the private research workbench. Under `src/moex_spread_lab/web/`,
`server.py` owns `ScreenerStore`, its lazy `ProofService`, request locks and search
history. `http_handler.py` owns framing, asset resolution and Host/Origin guards;
`dispatch.py` routes requests to `routes_data.py`, `routes_proof.py` and
`routes_dev.py`, and handles settings/timeframes. Bootstrap, strategy schemas,
coverage and global refresh live in `routes_data.py`; proof catalog and execution
live in `routes_proof.py`. Strategy evaluation, accounting and matched LQDT results
belong to downstream packages, not the UI.

## Run and public surface

From the workspace root:

```sh
MOEX_OFFLINE_ONLY=1 uv run --no-sync python -m moex_spread_lab.cli screener --root . --port 8765
```

CLI discovery uses `moex_spread_lab.web.cli:register` for `screener` and
`install-workstation-daemon`. Python exports from `moex_spread_lab.web` are
`LoopbackHTTPServer`, `ScreenerStore`, `make_handler`, `serve`,
`strategy_registry_payload`, `STATIC_DIR` and `VENDOR_DIR`. The selected root
supplies local research inputs and preferences; successful searches are recorded
in `proof-searches.jsonl`.

| Method | Route | Contract |
|---|---|---|
| GET | `/`, `/proof` | Workbench; deep links select universe/pair/asset/strategy. |
| GET | `/static/**`, `/vendor/lightweight-charts.standalone.production.js` | Same-origin UI assets. |
| GET | `/api/bootstrap` | One snapshot for page load: settings, timeframes, strategy schemas, catalog and coverage, all bound to one verified Data Mart `dataset_epoch`; fails if the catalog generation and the mart disagree. |
| GET | `/api/proof/catalog`, `/api/strategies` | Available windows and strategy schemas. |
| GET | `/api/proof/coverage` | Data Mart coverage health for the current research timeframe. |
| GET | `/api/data/refresh/status` | Offline-only flag, last refresh report, whether a refresh is running, and coverage. |
| POST | `/api/proof/run`, `/api/proof/optimize`, `/api/proof/plateau`, `/api/proof/windows` | Proof, common-cohort search, diagnostics and window summaries. |
| POST | `/api/proof/context` | Read-only price inspection of one window (legs, coverage, diagnostics), explicitly not a financial proof; used for windows that cannot be simulated. |
| POST | `/api/data/refresh` | Single-flight data refresh (HTTP 409 while one runs); runs outside the dataset lock and publishes a new mart generation. |
| GET/POST | `/api/settings` | Global research preferences. |
| GET | `/api/timeframes` | Supported timeframes. |
| GET | `/api/dev/health` | Server, cache and worker health. |
| POST | `/api/dev/probe` | Non-persisting timing/profile/worker diagnostics. |

POST bodies must be JSON and fit the route's body limit. Proof POSTs return JSON
unless `X-Progress-Stream: 1` requests NDJSON `progress`, `result` or `error`
records; clients must inspect streamed errors even after HTTP headers succeed.
Disconnected clients cancel expensive work. Concurrent searches receive HTTP 409.

## Locality and presentation

- The CLI binds `127.0.0.1` by default. `MSL_ALLOWED_HOSTS` accepts exact
  comma-separated preview/proxy hosts or `*`; it controls Host/Origin admission,
  not the bind address or authentication. A loopback `Host` (`127.0.0.1`,
  `localhost`, any loopback literal) is accepted only from a loopback peer, so
  binding `0.0.0.0` does not expose the API to a client that spoofs the header;
  a preview host is admitted by its allowlist name alone because the request
  arrives through the proxy. Development routes additionally require
  a loopback peer, local Host and absent/local Origin, regardless of preview opt-ins.
- Transport uses persistent `HTTP/1.1` connections, `nosniff` and CSP. Static
  assets emit `Cache-Control: no-cache` with content `ETag` (`304 Not Modified`)
  and run without acquiring `dataset_lock`; API responses use `no-store` (with
  `gzip` compression for larger JSON payloads) and NDJSON streams close cleanly.
  Scripts and connections are same-origin; objects and framing are forbidden.
- `static/index.html`, native acyclic `static/js/` modules and
  `static/css/layout.css` render the API data. Charting uses vendored
  [Lightweight Charts 5.4.0, Apache-2.0](../src/moex_spread_lab/web/vendor/README.md),
  never a CDN. Cumulative net and drawdown share the timeline but have separate
  ruble scales. The `Просадка` pane starts collapsed and shows cumulative net
  minus its running peak, not the summary's drawdown relative to LQDT.
- Unavailable metrics retain their missing-value semantics and explanations;
  same-bar fills remain diagnostic. Independent window studies are not a shared
  capital portfolio or trading authorization. Numerical rules live in the
  [proof contract](../../proof/docs/execution-proof.md).

## Verification

```sh
uv run pytest packages/web/tests -q
MOEX_OFFLINE_ONLY=1 uv run --with playwright python scripts/run_browser_smokes.py
```

The runner discovers domain suites in `tests/browser/` and supports `--filter`.
Browser checks use isolated synthetic workspaces; install Playwright Chromium
before running them. Set `MOEX_OFFLINE_ONLY=1` in standalone harnesses to prevent
live ISS retrieval. Full delivery verification is `./scripts/verify.py --profile full`.

## Historical-window rows (#433–#435)

Rows show selection (available rows only), far-leg ticker, start month, rounded
calendar months, trade count and three-significant-digit annual excess. Exact
window dates and calculation diagnostics remain in tooltips. Duration uses whole
calendar month differences plus the day-of-month fraction of the starting month,
then rounds to the nearest integer; it is not a trading-session count. Only the
checkbox column has an explicit width; the table uses automatic column layout.

`window-memory.js` separates the last simulated request/result of each target from
the current editor draft. A manual/automatic selector change cannot reinterpret an
unrelated row's cache entry. Completed individual proofs and completed successful
cohort reports record cloned request/reading snapshots; cohort responses include a
compact `window_reading` from the actual member report, not a newly rerun strategy.
Opening a row restores the strategy selector to that window's last simulated strategy, together with its saved parameters (per-window strategy restore). After a catalog rebuild (data refresh or timeframe switch), memory for windows that left the catalog, and for plans whose strategy the active timeframe cannot run, is pruned, and checks on windows that are no longer available are dropped (#482). Initial
background requests pin their default plans; a slow response cannot replace a newer
snapshot. Global research settings and dataset epoch remain part of cache identity;
a result from a different context is not displayed as current. This is page-session
state, not a promise of persistence across browser restarts.

A failed strategy search includes a counted `rejection_summary` of reasons recorded
for the tested proposals. Group evaluation can stop at its first inadmissible member;
the summary is not an exhaustive audit of every member, and finite optimizer failure
is not proof that no feasible parameter vector exists. Market-data availability,
robustness sample size and capital/margin feasibility remain separate contracts.
The 24-observation robustness warning is not by itself a search-admission rejection.

When global settings invalidate an old snapshot, replay retains its strategy and
signal parameters, not the resolved per-run capital, slippage, quantity or execution
reference metadata that a cohort selection may embed. Timeframe and fill are renewed
from the current research settings. The original snapshot stays immutable for its
own tooltip/context; no old per-run metadata may override new global settings.
