#!/usr/bin/env python3
"""Detect magic numbers outside the canonical registry (issue #401, D3).

Scans production source for numeric literals that are NOT:

* in the registry file(s) — exempt by design (the single source of truth);
* documentation: ``.md`` files, comments, docstrings, string literals;
* in the curated non-magic allowlist (genuinely derived/obvious values);
* in the baseline snapshot (``scripts/.magic_baseline.json``) — the set of
  literals present before migration began, tightened slice by slice;
* marked with an inline opt-out: ``# magic-ok: <reason>`` (JS: ``// magic-ok: <reason>``);
  a marker without a reason fails the check (no silent suppression).

Also enforces the rationale gate (issue #401, D4): every ``UPPER_SNAKE`` numeric
constant in the registry must carry a ``why:`` comment in business language.

Exit non-zero on any violation. Designed to run in CI / ``check_health.sh`` with
only the stdlib, mirroring ``scripts/check_health.py``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Registry file(s) exempt from scanning and the source of truth for values.
# Python and the browser cannot share a module, so each runtime keeps one registry
# (issue #401, slices 1 and 5): the core Python module and the UI's ES module.
REGISTRY_FILES = [
    ROOT / "packages" / "core" / "src" / "moex_spread_lab" / "core" / "constants.py",
    ROOT
    / "packages"
    / "web"
    / "src"
    / "moex_spread_lab"
    / "web"
    / "static"
    / "js"
    / "constants.js",
]
BASELINE_PATH = ROOT / "scripts" / ".magic_baseline.json"

# Curated, genuinely non-magic values that stay allowed forever (the end-state
# allowlist). These are derived/obvious quantities, not tunable judgment calls.
NON_MAGIC = {
    "0",
    "1",
    "2",
    "3",
    "4",  # identity / ordinal / `*2` doubling
    "24",
    "60",
    "365",
    "86400",  # calendar/time basis (documented in registry)
    "512",
    "1024",
    "4096",
    "256",  # binary buffer/IO granularity
}

# Locations never scanned.
EXCLUDE_DIRS = {
    ".git",
    "docs",
    "vendor",
    "node_modules",
    "__pycache__",
    ".venv",
    ".arena",
    ".next",
    "dist",
    "build",
    ".pytest_cache",
}
PY_TEST_MARKER = "tests"  # any path segment named "tests" is skipped

MAGIC_OK_PY = "# magic-ok:"
MAGIC_OK_JS = "// magic-ok:"

NUM_RE = re.compile(r"(?<![\w.])(\d[\d_]*(?:\.\d+)?(?:[eE][+-]?\d+)?j?)(?![\w.])")

UPPER_ASSIGN_RE = re.compile(r"^\s*([A-Z_][A-Z0-9_]*)\s*=")


def _wanted_py(dirpath: str, fn: str) -> bool:
    """Whether a walked file is a scan target (production .py, not registry/self)."""
    if not fn.endswith(".py"):
        return False
    if PY_TEST_MARKER in Path(dirpath).parts:
        return False
    p = Path(dirpath) / fn
    return p not in REGISTRY_FILES and p != Path(__file__).resolve()


def py_files() -> list[Path]:
    out = []
    for base in ("src", "packages", "scripts"):
        d = ROOT / base
        if not d.exists():
            continue
        for dirpath, dirnames, filenames in os.walk(d):
            dirnames[:] = [n for n in dirnames if n not in EXCLUDE_DIRS]
            out.extend(Path(dirpath) / fn for fn in filenames if _wanted_py(dirpath, fn))
    return out


def js_files() -> set[Path]:
    out = set()
    base = ROOT / "packages" / "web" / "src"
    if not base.exists():
        return out
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [n for n in dirnames if n not in EXCLUDE_DIRS]
        for fn in filenames:
            path = Path(dirpath) / fn
            if (
                fn.endswith((".js", ".ts"))
                and not fn.endswith(".d.ts")
                and path not in REGISTRY_FILES
            ):
                out.add(path)
    return out


def _blank(segment: str) -> str:
    """Replace every non-newline character with a space (keeps line structure)."""
    return re.sub(r"[^\n]", " ", segment)


def _skip_block_comment(src: str, start: int) -> int:
    """Index just past the `*/` closing a block comment opened at `start`."""
    end = src.find("*/", start + 2)
    return len(src) if end < 0 else end + 2


def _skip_string(src: str, start: int) -> int:
    """Index just past the closing quote of the literal opened at `start`."""
    quote, index, size = src[start], start + 1, len(src)
    while index < size:
        if src[index] == "\\":
            index += 2
        elif src[index] == quote:
            return index + 1
        else:
            index += 1
    return size


def _mask_template(src: str, start: int, out: list[str]) -> int:
    """Mask the template literal opened at `start`; return the index past its end.

    The literal text is prose and is blanked, but every `${...}` interpolation is
    code: it is masked recursively (its own strings/comments blanked, its numbers
    kept) so a literal such as `${x * 1.5}` is still scanned.
    """
    out.append(" ")
    index, size = start + 1, len(src)
    while index < size:
        if src[index] == "\\":
            out.append(_blank(src[index : index + 2]))
            index += 2
        elif src[index] == "`":
            out.append(" ")
            return index + 1
        elif src.startswith("${", index):
            out.append("  ")
            index = _mask_code(src, index + 2, out, closing="}")
        else:
            out.append(_blank(src[index]))
            index += 1
    return size


def _mask_code(src: str, index: int, out: list[str], closing: str = "") -> int:
    """Copy code from `index`, blanking comments and literals, until `closing`.

    With `closing="}"` the scan stops after the brace that balances an opened
    `${`, so nested object literals and blocks inside an interpolation are kept.
    """
    size, depth = len(src), 0
    while index < size:
        char = src[index]
        if closing and char == closing and depth == 0:
            out.append(" ")
            return index + 1
        if src.startswith("//", index):
            end = src.find("\n", index)
            end = size if end < 0 else end
        elif src.startswith("/*", index):
            end = _skip_block_comment(src, index)
        elif char == "`":
            index = _mask_template(src, index, out)
            continue
        elif char in "\"'":
            end = _skip_string(src, index)
        else:
            depth += (char == "{") - (char == "}")
            out.append(char)
            index += 1
            continue
        out.append(_blank(src[index:end]))
        index = end
    return size


def _mask_js(src: str) -> str:
    """Blank out comments and string/template text, preserving line breaks.

    Numbers inside prose are documentation, not parameters: a hint string such as
    "20 observations" or an ISO offset inside a regex must not be flagged, and
    keeping the offsets identical lets violations still report real line numbers.
    Template `${...}` interpolations are code and stay visible to the scan.
    """
    out: list[str] = []
    _mask_code(src, 0, out)
    return "".join(out)


def scan_py(path: Path, violations: list[str], baseline: set[str]) -> None:
    try:
        with open(path, "rb") as fh:
            tokens = list(tokenize.tokenize(fh.readline))
    except (OSError, tokenize.TokenError):
        return
    for tok in tokens:
        if tok.type != tokenize.NUMBER:
            continue
        raw = tok.string
        if raw in NON_MAGIC or raw in baseline:
            continue
        line = tok.line or ""
        if MAGIC_OK_PY in line:
            reason = line.split(MAGIC_OK_PY, 1)[1].strip()
            if not reason:
                violations.append(f"{path}:{tok.start[0]}: magic-ok marker without a reason")
            continue
        violations.append(f"{path}:{tok.start[0]}: {raw}  :: {line.strip()[:90]}")


def _scan_js_line(
    path: Path,
    i: int,
    code: str,
    violations: list[str],
    baseline: set[str],
    source: str = "",
) -> None:
    """Flag real code literals on one masked line; `source` is used for the snippet."""
    if MAGIC_OK_JS in source:
        reason = source.split(MAGIC_OK_JS, 1)[1].strip()
        if not reason:
            violations.append(f"{path}:{i}: magic-ok marker without a reason")
        return
    for m in NUM_RE.finditer(code):
        _check_js_token(path, i, source or code, m.group(1), violations, baseline)


def _check_js_token(
    path: Path, i: int, line: str, token: str, violations: list[str], baseline: set[str]
) -> None:
    raw = token.replace("_", "")
    # keep the original token shape for baseline matching
    if raw in NON_MAGIC or token in baseline:
        return
    try:
        float(raw)
    except ValueError:
        return
    # Same rule as Python: every numeric literal outside NON_MAGIC is flagged.
    violations.append(f"{path}:{i}: {token}  :: {line.strip()[:90]}")


def scan_js(path: Path, violations: list[str], baseline: set[str]) -> None:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return
    code_lines = _mask_js(text).splitlines()
    original = text.splitlines()
    for i, line in enumerate(code_lines, 1):
        source = original[i - 1] if i <= len(original) else line
        _scan_js_line(path, i, line, violations, baseline, source)


def _has_rationale(statement: list[str]) -> bool:
    """True when some line carries a `why:` followed by actual text (not an empty marker)."""
    return any(part.split("why:", 1)[1].strip(" \t*/#") for part in statement if "why:" in part)


def _rationale_gaps(registry: Path, lines: list[str]) -> list[str]:
    """Violations for UPPER_SNAKE assignments whose statement lacks a `why:`."""
    gaps: list[str] = []
    idx = 0
    while idx < len(lines):
        line = lines[idx]
        match = UPPER_ASSIGN_RE.match(line)
        if not match or line.lstrip().startswith("#"):
            idx += 1
            continue
        # Gather the whole statement: wrapped assignments keep their trailing
        # `why:` comment on the closing-paren line, not the assignment line.
        statement = [line]
        depth = line.count("(") - line.count(")")
        while depth > 0 and idx + 1 < len(lines):
            idx += 1
            statement.append(lines[idx])
            depth += lines[idx].count("(") - lines[idx].count(")")
        if not _has_rationale(statement):
            gaps.append(
                f"{registry}:{idx + 1 - len(statement) + 1}: constant missing business `why:`"
                f"  :: {statement[0].strip()[:90]}"
            )
        idx += 1
    return gaps


# `export const NAME = <number>` in the UI registry; the statement ends at the
# first `;` so a wrapped declaration still gets its trailing `why:` comment.
JS_EXPORT_RE = re.compile(r"^export const ([A-Z0-9_]+) =")


def _js_rationale_gaps(registry: Path, lines: list[str]) -> list[str]:
    """Violations for UI registry constants whose declaration lacks a `why:`."""
    gaps: list[str] = []
    idx = 0
    while idx < len(lines):
        if not JS_EXPORT_RE.match(lines[idx]):
            idx += 1
            continue
        statement = [lines[idx]]
        while ";" not in statement[-1] and idx + 1 < len(lines):
            idx += 1
            statement.append(lines[idx])
        if not _has_rationale(statement):
            gaps.append(
                f"{registry}:{idx + 1 - len(statement) + 1}: constant missing business `why:`"
                f"  :: {statement[0].strip()[:90]}"
            )
        idx += 1
    return gaps


def check_rationale(violations: list[str]) -> None:
    """D4 gate: every constant in either runtime registry needs a `why:`."""
    for registry in REGISTRY_FILES:
        if not registry.exists():
            continue
        lines = registry.read_text(encoding="utf-8").splitlines()
        if registry.suffix == ".js":
            violations.extend(_js_rationale_gaps(registry, lines))
        else:
            violations.extend(_rationale_gaps(registry, lines))


def collect_baseline() -> set[str]:
    if not BASELINE_PATH.exists():
        return set()
    try:
        data = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()
    return set(data.get("literals", []))


def _collect_py_literals(found: set[str]) -> None:
    for p in py_files():
        try:
            with open(p, "rb") as fh:
                toks = list(tokenize.tokenize(fh.readline))
        except (OSError, tokenize.TokenError):
            continue
        found.update(tok.string for tok in toks if tok.type == tokenize.NUMBER)


def _collect_js_literals(found: set[str]) -> None:
    for p in js_files():
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for original, line in zip(text.splitlines(), _mask_js(text).splitlines(), strict=False):
            if MAGIC_OK_JS in original:
                continue
            found.update(m.group(1) for m in NUM_RE.finditer(line))


def emit_baseline() -> None:
    found: set[str] = set()
    _collect_py_literals(found)
    _collect_js_literals(found)
    BASELINE_PATH.write_text(
        json.dumps({"literals": sorted(found)}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(f"baseline: {len(found)} distinct literals written to {BASELINE_PATH}")


def main() -> int:
    ap = argparse.ArgumentParser(description="Detect magic numbers outside the registry.")
    ap.add_argument(
        "--emit-baseline",
        action="store_true",
        help="scan the current tree and write scripts/.magic_baseline.json, then exit",
    )
    ap.add_argument(
        "--no-baseline", action="store_true", help="ignore the baseline (strict ratchet mode)"
    )
    args = ap.parse_args()

    if args.emit_baseline:
        emit_baseline()
        return 0

    baseline = set() if args.no_baseline else collect_baseline()
    violations: list[str] = []

    for p in py_files():
        scan_py(p, violations, baseline)
    for p in js_files():
        scan_js(p, violations, baseline)
    check_rationale(violations)

    if violations:
        print("magic-number check FAILED:")
        for v in violations:
            print("  " + v)
        return 1
    print("magic-number check OK: no unapproved literals outside the registry.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:
        # Downstream (e.g. `| head`) closed the pipe; not a check failure.
        sys.exit(0)
