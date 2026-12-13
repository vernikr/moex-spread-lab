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
const {{ fmt, pct, rub, signed, px, minus, normalizeZero }} = await import({json.dumps((_JS_DIR / "format.js").as_uri())});
const {{ PCT_MAX_FRACTION_DIGITS }} = await import({json.dumps((_JS_DIR / "constants.js").as_uri())});
const values = [null, undefined, 0, -0, 1, -1, 0.005, -0.005, 123456.789,
  -123456.789, 1e-12, 1e20, 1e100, NaN, Infinity, -Infinity, '1234.567', '', true];
for (let repeat = 0; repeat < 3; repeat++) {{
  for (const v of values) {{
    for (let d = 0; d <= 20; d++) {{
      const expected = v == null ? '—' : Number(v).toLocaleString('ru-RU', {{minimumFractionDigits:d, maximumFractionDigits:d}});
      assert.equal(fmt(v, d), expected === `-${{Number(0).toLocaleString('ru-RU', {{minimumFractionDigits:d, maximumFractionDigits:d}})}}` ? expected.slice(1) : expected);
    }}
    assert.equal(pct(v), Number(v).toLocaleString('ru-RU', {{maximumFractionDigits:PCT_MAX_FRACTION_DIGITS}}) + '%');
    // Signed amounts never render a negative zero: an exact zero reads "0,00".
    const zeroSafe = v === 0 ? 0 : v;
    assert.equal(rub(v, 2), v == null ? '—' : `${{v > 0 ? '+' : ''}}${{fmt(zeroSafe, 2)}} ₽`);
    assert.equal(signed(v), v == null ? '—' : `${{v > 0 ? '+' : ''}}${{fmt(zeroSafe, 2)}}`);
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


@pytest.mark.skipif(not shutil.which("node"), reason="Node is optional")
def test_signed_amounts_never_show_a_negative_zero_or_a_doubled_minus() -> None:
    """Issue #509: tiles, journal and tooltips must not print a negative zero."""
    script = f"""
import assert from 'node:assert/strict';
const {{ rub, signed, minus, normalizeZero }} = await import({json.dumps((_JS_DIR / "format.js").as_uri())});

assert.equal(normalizeZero(-0), 0);
assert.equal(Object.is(normalizeZero(-0), 0), true);
assert.equal(normalizeZero(-5), -5);
assert.equal(normalizeZero(null), null);

assert.equal(rub(-0.004, 2), '0,00 ₽');
assert.equal(rub(-0.4, 0), '0 ₽');
assert.equal(minus(-0.004, 2), '0,00');
assert.equal(rub(-0, 2), '0,00 ₽');
assert.equal(rub(0, 2), '0,00 ₽');
assert.equal(signed(-0), '0,00');
assert.equal(rub(-12.5, 2), '-12,50 ₽');

// A magnitude rendered as a subtraction keeps one minus sign and no negative zero.
assert.equal(minus(0, 2), '0,00');
assert.equal(minus(-0, 2), '0,00');
assert.equal(minus(12.5, 2), '−12,50');
assert.equal(minus(-12.5, 2), '−12,50');
assert.equal(minus(null, 2), '—');

for (const value of [-0, 0, -0.004, 0.004]) {{
  const text = minus(value, 2);
  assert.ok(!text.includes('-0'), text);
  assert.ok(!text.includes('--'), text);
}}
"""
    subprocess.run(
        ["node", "--no-warnings", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        check=True,
    )
