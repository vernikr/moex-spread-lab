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
    assert _exports("dom.js") == {"$", "el", "escapeHtml", "status", "bindBackdropClose"}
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
