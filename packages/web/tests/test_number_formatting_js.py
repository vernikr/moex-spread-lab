"""Locale formatter reuse must preserve every displayed numeric string."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

_JS_DIR = Path(__file__).resolve().parents[1] / "src/moex_spread_lab/web/static/js"


@pytest.mark.skipif(not shutil.which("node"), reason="Node is optional")
def test_reused_number_formatters_preserve_output_and_avoid_per_cell_construction() -> None:
    script = f"""
import assert from 'node:assert/strict';
const NativeFormat = Intl.NumberFormat;
let constructions = 0;
Intl.NumberFormat = class extends NativeFormat {{
  constructor(...args) {{ super(...args); constructions++; }}
}};
const {{ fmt, pct, rub, signed, px }} = await import({json.dumps((_JS_DIR / "dom.js").as_uri())});
const {{ PCT_MAX_FRACTION_DIGITS }} = await import({json.dumps((_JS_DIR / "constants.js").as_uri())});
const values = [null, undefined, 0, -0, 1, -1, 0.005, -0.005, 123456.789,
  -123456.789, 1e-12, 1e20, 1e100, NaN, Infinity, -Infinity, '1234.567', '', true];
for (let repeat = 0; repeat < 3; repeat++) {{
  for (const v of values) {{
    for (let d = 0; d <= 20; d++) {{
      const expected = v == null ? '—' : Number(v).toLocaleString('ru-RU', {{minimumFractionDigits:d, maximumFractionDigits:d}});
      assert.equal(fmt(v, d), expected);
    }}
    assert.equal(pct(v), Number(v).toLocaleString('ru-RU', {{maximumFractionDigits:PCT_MAX_FRACTION_DIGITS}}) + '%');
    assert.equal(rub(v, 2), v == null ? '—' : `${{v > 0 ? '+' : ''}}${{fmt(v, 2)}} ₽`);
    assert.equal(signed(v), v == null ? '—' : `${{v > 0 ? '+' : ''}}${{fmt(v, 2)}}`);
    assert.equal(typeof px(v), 'string');
  }}
}}
assert.equal(constructions, 22); // 21 fixed precisions plus one percent formatter.
const before = constructions;
for (let i = 0; i < 10000; i++) {{ fmt(i / 7, 2); pct(i / 11); }}
assert.equal(constructions, before);
assert.throws(() => fmt(1, -1), RangeError);
assert.throws(() => fmt(1, 101), RangeError);
assert.equal(fmt(null, -1), '—'); // Missing values retain the original short circuit.
"""
    subprocess.run(
        ["node", "--no-warnings", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        check=True,
    )
