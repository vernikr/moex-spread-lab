"""Split UI modules and pointer dragging preserve their public behaviour."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

_JS_DIR = Path(__file__).resolve().parents[1] / "src/moex_spread_lab/web/static/js"


def _exports(name: str) -> set[str]:
    source = (_JS_DIR / name).read_text(encoding="utf-8")
    return set(re.findall(r"^export\s+(?:async\s+)?(?:const|function)\s+([\w$]+)", source, re.M))


def test_ui_helpers_live_in_their_own_modules() -> None:
    assert _exports("dom.js") == {
        "$",
        "el",
        "escapeHtml",
        "status",
        "bindBackdropClose",
        "appendTooltipLine",
    }
    assert _exports("http.js") == {"api", "apiStream"}
    assert _exports("progress.js") == {
        "startProgress",
        "startWaiting",
        "updateProgressChannel",
        "finishProgress",
    }
    assert {"fmt", "chartTime", "axisDateText", "COLORS"} <= _exports("format.js")
    picker = (_JS_DIR / "picker.js").read_text(encoding="utf-8")
    assert "localStorage" not in picker
    assert "setPointerCapture" not in picker


@pytest.mark.skipif(not shutil.which("node"), reason="Node is optional")
def test_http_module_preserves_ndjson_progress_results_and_stale_epoch_event() -> None:
    script = f"""
import assert from 'node:assert/strict';
const listeners = new Map();
globalThis.document = {{
  addEventListener(type, listener) {{
    if (!listeners.has(type)) listeners.set(type, new Set());
    listeners.get(type).add(listener);
  }},
  removeEventListener(type, listener) {{ listeners.get(type)?.delete(listener); }},
  dispatchEvent(event) {{ for (const listener of listeners.get(event.type) || []) listener(event); }},
}};
globalThis.CustomEvent = class {{ constructor(type, init) {{ this.type = type; this.detail = init.detail; }} }};
const {{ api, apiStream }} = await import({json.dumps((_JS_DIR / "http.js").as_uri())});
const encoder = new TextEncoder();
const chunks = [
  encoder.encode('{{"type":"progress","stage":"run","percent":35}}\\n'),
  encoder.encode('{{"type":"result","data":{{"run_id":"fixture"}}}}'),
];
let readIndex = 0;
let requestInit;
globalThis.window = {{ fetch: async (_path, init) => {{
  requestInit = init;
  return {{
    ok: true,
    headers: {{ get: name => name === 'Content-Type' ? 'application/x-ndjson' : null }},
    body: {{ getReader: () => ({{ read: async () => readIndex < chunks.length
      ? {{ value: chunks[readIndex++], done: false }} : {{ done: true }} }}) }},
  }};
}} }};
const progress = [];
const result = await apiStream('/api/proof/run', {{ dataset_epoch: 'e' }}, null, event => progress.push(event));
assert.equal(requestInit.method, 'POST');
assert.equal(requestInit.headers['X-Progress-Stream'], '1');
assert.deepEqual(result, {{ run_id: 'fixture' }});
assert.equal(progress.length, 1);
assert.equal(progress[0].percent, 35);

let staleEpoch = 0;
document.addEventListener('moex:stale-epoch', () => staleEpoch++);
window.fetch = async () => ({{ ok: false, status: 409, json: async () => ({{ error: 'dataset_epoch mismatch' }}) }});
await assert.rejects(api('/api/proof/catalog'), /Данные обновились/);
assert.equal(staleEpoch, 1);
"""
    result = subprocess.run(
        ["node", "--no-warnings", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(not shutil.which("node"), reason="Node is optional")
def test_shared_pointer_drag_filters_pointer_ids_and_finishes_consistently() -> None:
    script = f"""
import assert from 'node:assert/strict';
const {{ bindPointerDrag }} = await import({json.dumps((_JS_DIR / "pointer-drag.js").as_uri())});
class Handle {{
  listeners = new Map();
  captures = new Set();
  addEventListener(type, fn) {{ if (!this.listeners.has(type)) this.listeners.set(type, new Set()); this.listeners.get(type).add(fn); }}
  removeEventListener(type, fn) {{ this.listeners.get(type)?.delete(fn); }}
  setPointerCapture(id) {{ this.captures.add(id); }}
  hasPointerCapture(id) {{ return this.captures.has(id); }}
  releasePointerCapture(id) {{ this.captures.delete(id); }}
  fire(type, event) {{ for (const fn of this.listeners.get(type) || []) fn({{type, ...event}}); }}
}}
const handle = new Handle();
const moves = [];
const finishes = [];
bindPointerDrag(handle, {{ axis: 'x', start: event => ({{ startX: event.clientX }}),
  move: (_event, delta, context) => moves.push([delta, context.startX]),
  finish: event => finishes.push(event.type) }});
let prevented = 0;
handle.fire('pointerdown', {{button: 2, pointerId: 4, clientX: 10, preventDefault: () => prevented++}});
assert.equal(prevented, 0);
handle.fire('pointerdown', {{button: 0, pointerId: 4, clientX: 10, preventDefault: () => prevented++}});
assert.equal(prevented, 1);
assert.equal(handle.hasPointerCapture(4), true);
handle.fire('pointermove', {{pointerId: 8, clientX: 90}});
handle.fire('pointermove', {{pointerId: 4, clientX: 17}});
handle.fire('pointerup', {{pointerId: 4, clientX: 20}});
assert.deepEqual(moves, [[7, 10], [10, 10]]);
assert.deepEqual(finishes, ['pointerup']);
assert.equal(handle.hasPointerCapture(4), false);
assert.equal(handle.listeners.get('pointermove').size, 0);

handle.fire('pointerdown', {{button: 0, pointerId: 5, clientX: 2, preventDefault: () => undefined}});
handle.fire('pointercancel', {{pointerId: 5, clientX: 30}});
assert.deepEqual(moves.at(-1), [10, 10]);
assert.deepEqual(finishes, ['pointerup', 'pointercancel']);
assert.equal(handle.hasPointerCapture(5), false);
"""
    subprocess.run(
        ["node", "--no-warnings", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        check=True,
    )


def test_show_pipeline_and_chart_context_are_decomposed_once() -> None:
    app = (_JS_DIR / "app.js").read_text(encoding="utf-8")
    show_start = app.index("async function show(")
    show_end = app.index("\non(EVENTS.SCHEDULE", show_start)
    show = app[show_start:show_end]
    assert "resolvePlan(fromSearch, inspectOnly)" in app
    assert "runProof(context)" in show
    assert "runPlateau(context, proof)" in show
    assert "paint(context, plateau)" in show
    assert app.count("function renderEmptyProof(") == 1
    assert app.count("renderEmptyProof(chartBanner") == 1
    assert app.count("renderEmptyProof(chartEmpty") == 1

    charts = (_JS_DIR / "charts.js").read_text(encoding="utf-8")
    assert charts.count("S.some(r => r.spread_last_trade_rel != null)") == 1
    assert charts.count("state.payload.window?.price_source === 'synthetic_leg_proxy'") == 1
    assert charts.count("const showLast = normMode === 'raw' && hasLast;") == 1


@pytest.mark.skipif(not shutil.which("node"), reason="Node is optional")
def test_settings_identity_separates_execution_freshness_from_persisted_changes() -> None:
    script = f"""
import assert from 'node:assert/strict';
const {{executionSettingsKey, allSettingsKey}} = await import({json.dumps((_JS_DIR / "settings-identity.js").as_uri())});
const base = {{
  validation_percent:0, slippage_ticks:2.5, entry_volume_cap_percent:5, initial_capital_rub:30000,
  liquidity_period:'full', liquidity_timeframe:'global', timeframe:'1d', price_fill:'reference_same_bar',
  random_seed:0, margin_method:'constant_10pct_larger_leg', optuna_trials:40, optuna_startup_trials:8,
  search_start_parameters:{{mean_reversion:{{lookback:20, entry_z:2}}}},
  search_parameter_bounds:{{mean_reversion:{{lookback:{{low:5,high:40}}}}}},
}};
const reordered = {{...base,
  search_start_parameters:{{mean_reversion:{{entry_z:2, lookback:20}}}},
  search_parameter_bounds:{{mean_reversion:{{lookback:{{high:40,low:5}}}}}},
}};
assert.equal(allSettingsKey(base), allSettingsKey(reordered));
assert.equal(executionSettingsKey(base), executionSettingsKey(reordered));
for (const field of ['optuna_trials','optuna_startup_trials','search_start_parameters','search_parameter_bounds']) {{
  const changed = structuredClone(base);
  if (field === 'search_start_parameters') changed[field].mean_reversion.lookback++;
  else if (field === 'search_parameter_bounds') changed[field].mean_reversion.lookback.high++;
  else changed[field]++;
  assert.notEqual(allSettingsKey(base), allSettingsKey(changed), field);
  assert.equal(executionSettingsKey(base), executionSettingsKey(changed), field);
}}
const executionChange = {{...base, initial_capital_rub:60000}};
assert.notEqual(executionSettingsKey(base), executionSettingsKey(executionChange));
assert.notEqual(allSettingsKey(base), allSettingsKey(executionChange));
"""
    subprocess.run(
        ["node", "--no-warnings", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        check=True,
    )


@pytest.mark.skipif(not shutil.which("node"), reason="Node is optional")
def test_trade_event_index_is_shared_and_preserves_partial_and_terminal_events() -> None:
    script = f"""
import assert from 'node:assert/strict';
const {{indexTradeEventsByDate}} = await import({json.dumps((_JS_DIR / "trade-events.js").as_uri())});
const partial = {{date:'2026-01-02',kind:'partial',executed:true,quantity:2,remaining_quantity:2}};
const final = {{date:'2026-01-03',kind:'final',executed:true,quantity:2,remaining_quantity:0}};
const trades = [
  {{number:1,quantity:4,entry:{{date:'2026-01-01'}},exit:final,exit_fills:[partial,final]}},
  {{number:2,quantity:3,open_at_end:true,entry:{{date:'2026-01-04'}},exit:{{date:'2026-01-05'}}}},
];
const events = indexTradeEventsByDate(trades);
assert.deepEqual(events['2026-01-01'].map(e=>[e.side,e.kind,e.quantity]), [['entry','ENTRY',4]]);
assert.deepEqual(events['2026-01-02'].map(e=>[e.side,e.kind,e.quantity]), [['exit','PARTIAL_EXIT',2]]);
assert.deepEqual(events['2026-01-03'].map(e=>[e.side,e.kind,e.quantity]), [['exit','EXIT',2]]);
assert.deepEqual(events['2026-01-05'].map(e=>[e.side,e.kind,e.quantity]), [['exit','TERMINAL',3]]);
assert.equal(events['2026-01-02'][0].t, trades[0]);
"""
    subprocess.run(
        ["node", "--no-warnings", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        check=True,
    )
    for name in ("charts.js", "ledger.js"):
        source = (_JS_DIR / name).read_text(encoding="utf-8")
        assert "indexTradeEventsByDate" in source
    assert "function indexEventsByDate" not in (_JS_DIR / "charts.js").read_text(encoding="utf-8")
    assert "const events = {};" not in (_JS_DIR / "ledger.js").read_text(encoding="utf-8")


@pytest.mark.skipif(not shutil.which("node"), reason="Node is optional")
def test_refresh_and_diagnostic_reasons_share_variant_dictionary() -> None:
    codes = [
        "historical_fx_swap_unsupported",
        "contract_terms_missing",
        "candle_history_unverified",
        "candle_retrieval_gap",
        "candle_source_inconsistent",
        "invalid_data",
        "candle_retrieval_unverified",
    ]
    script = f"""
import assert from 'node:assert/strict';
const {{REASON_DICTIONARY}} = await import({json.dumps((_JS_DIR / "data-reasons.js").as_uri())});
const codes = {json.dumps(codes)};
for (const code of codes) {{
  const reason = REASON_DICTIONARY[code];
  assert.equal(typeof reason.short, 'string', code);
  assert.equal(typeof reason.body, 'function', code);
  assert.equal(typeof reason.report, 'string', code);
}}
assert.match(REASON_DICTIONARY.candle_history_unverified.body(), /прежний набор остаётся активным/);
assert.match(REASON_DICTIONARY.candle_history_unverified.report, /Прежний набор сохранён/);
"""
    subprocess.run(
        ["node", "--no-warnings", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        check=True,
    )
    refresh = (_JS_DIR / "data-refresh.js").read_text(encoding="utf-8")
    assert "const REASONS" not in refresh
    assert "REASON_DICTIONARY[code]?.report" in refresh


def test_crosshair_tooltip_uses_the_safe_dom_helper() -> None:
    charts = (_JS_DIR / "charts.js").read_text(encoding="utf-8")
    assert "appendTooltipLine" in charts
    assert "tooltipContent" in charts
    assert "innerHTML" not in charts
    assert "escapeHtml" not in charts


def test_chart_and_parameter_inputs_use_single_holders() -> None:
    state = (_JS_DIR / "state.js").read_text(encoding="utf-8")
    assert re.search(r"^\s*chart: null,\s*markers: null,?$", state, re.M)
    assert "charts: []" not in state
    assert "markersApis" not in state
    assert "numericInputs" not in state

    ui_sources = "\n".join(
        (_JS_DIR / name).read_text(encoding="utf-8")
        for name in ("charts.js", "window-context.js", "strategy-form.js", "strategy-plans.js")
    )
    assert "state.charts" not in ui_sources
    assert "state.markersApis" not in ui_sources
    assert "numericInputs" not in ui_sources
    plans = (_JS_DIR / "strategy-plans.js").read_text(encoding="utf-8")
    for container in ("pair-params", "pair-plugin-params", "calendar-params"):
        assert f"#{container} .number-shell input" in plans
