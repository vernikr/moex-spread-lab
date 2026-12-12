"""The event registry and generation tokens are the shared UI async primitives."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

_JS_DIR = Path(__file__).resolve().parents[1] / "src/moex_spread_lab/web/static/js"


def test_custom_events_are_centralized() -> None:
    sources = {path.name: path.read_text(encoding="utf-8") for path in _JS_DIR.glob("*.js")}
    constructor = "new Custom" + "Event("
    event_prefix = "moex" + ":"
    assert {name for name, source in sources.items() if constructor in source} == {"events.js"}
    assert {name for name, source in sources.items() if event_prefix in source} == {"events.js"}


@pytest.mark.skipif(not shutil.which("node"), reason="Node is optional")
def test_event_helpers_and_generation_tokens() -> None:
    script = f"""
import assert from 'node:assert/strict';
const listeners = new Map();
globalThis.document = {{
  addEventListener(type, listener) {{
    if (!listeners.has(type)) listeners.set(type, new Set());
    listeners.get(type).add(listener);
  }},
  removeEventListener(type, listener) {{ listeners.get(type)?.delete(listener); }},
  dispatchEvent(event) {{
    for (const listener of listeners.get(event.type) || []) listener(event);
    return true;
  }},
}};
globalThis.CustomEvent = class {{
  constructor(type, {{ detail }}) {{ this.type = type; this.detail = detail; }}
}};
const {{ EVENTS, emit, on }} = await import({json.dumps((_JS_DIR / "events.js").as_uri())});
const eventNames = Object.values(EVENTS);
assert.equal(new Set(eventNames).size, eventNames.length);
let detail;
const unsubscribe = on(EVENTS.SCHEDULE, event => {{ detail = event.detail; }});
emit(EVENTS.SCHEDULE, 0);
assert.equal(detail, 0);
unsubscribe();
detail = undefined;
emit(EVENTS.SCHEDULE, 1);
assert.equal(detail, undefined);

const {{ createGeneration, generations }} = await import({json.dumps((_JS_DIR / "generation.js").as_uri())});
const generation = createGeneration();
const first = generation.next();
assert.equal(generation.isCurrent(first), true);
const second = generation.next();
assert.equal(generation.isCurrent(first), false);
assert.equal(generation.isCurrent(second), true);
const analysis = generations.analysis.next();
generations.status.next();
assert.equal(generations.analysis.isCurrent(analysis), true);
"""
    subprocess.run(
        ["node", "--no-warnings", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        check=True,
    )
