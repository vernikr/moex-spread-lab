#!/usr/bin/env python3
"""Workspace dependency-declaration gate: root ``src/`` plus every uv workspace member.

Each distribution is scanned with ``deptry --known-first-party moex_spread_lab`` so
split PEP 420 self-imports are not confused with an undeclared third-party package
(dist ``msl-<pkg>`` != import root ``moex_spread_lab``). Default deptry excludes apply
(``tests`` is not scanned): runtime wheels must declare what production code imports.
Direct ``msl-*`` import vs. declaration parity across subpackages is enforced on the
canonical AST in ``test_architecture_dag.py`` because deptry attributes every
``moex_spread_lab.*`` import to one top-level module.

Exit 0 = all targets clean, 1 = findings or invalid workspace layout, 2 = deptry
could not be executed.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeGuard

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.code_health_gate_common import tool  # noqa: E402

FIRST_PARTY = "moex_spread_lab"
DEFAULT_TIMEOUT = 60
MAX_WORKERS = 4
TAIL_LINES = 4
_SAFE_RE = re.compile(r"[^A-Za-z0-9_.-]+")


class LayoutError(RuntimeError):
    """Workspace targets cannot be discovered without risking a vacuous pass."""


@dataclass(frozen=True)
class Target:
    label: str
    cwd: Path
    scan: str


@dataclass(frozen=True)
class TargetResult:
    target: Target
    seconds: float
    findings: tuple[str, ...]
    returncode: int

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.findings


def _has_python(root: Path) -> bool:
    return root.is_dir() and any(root.rglob("*.py"))


def _is_str_list(value: Any) -> TypeGuard[list[str]]:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _member_matches(relative: str, members: list[str], exclude: list[str]) -> bool:
    included = any(fnmatch.fnmatch(relative, pattern) for pattern in members)
    return included and not any(fnmatch.fnmatch(relative, pattern) for pattern in exclude)


def discover_targets(root: Path) -> list[Target]:
    manifest = root / "pyproject.toml"
    try:
        with manifest.open("rb") as handle:
            data = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise LayoutError(f"cannot read {manifest}: {exc}") from exc
    workspace: dict[str, Any] = data.get("tool", {}).get("uv", {}).get("workspace", {})
    raw_members: Any = workspace.get("members", ["packages/*"])
    raw_exclude: Any = workspace.get("exclude", [])
    if not _is_str_list(raw_members) or not _is_str_list(raw_exclude):
        raise LayoutError("[tool.uv.workspace] members/exclude must be lists of strings")
    members, exclude = raw_members, raw_exclude
    packages = root / "packages"
    targets = [Target("root", root, "src")]
    if packages.is_dir():
        for path in sorted(packages.iterdir()):
            rel = f"packages/{path.name}"
            if (
                path.is_dir()
                and (path / "pyproject.toml").is_file()
                and _member_matches(rel, members, exclude)
            ):
                targets.append(Target(rel, path, "."))
    missing = [t.label for t in targets if not _has_python(t.cwd / "src")]
    if missing:
        raise LayoutError("no Python sources under src/ for: " + ", ".join(missing))
    return targets


def _format_findings(target: Target, raw: list[Any]) -> list[str]:
    lines: list[str] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        error = item.get("error") or {}
        loc = item.get("location") or {}
        file = loc.get("file") or "<unknown>"
        where = f"{file}:{loc['line']}" if loc.get("line") else str(file)
        code = error.get("code") or "DEP???"
        message = error.get("message") or str(item)
        lines.append(f"{target.label}: {where} {code} {message}")
    return lines


def _output_tail(stdout: str, stderr: str) -> list[str]:
    combined = [line for line in (stderr + "\n" + stdout).splitlines() if line.strip()]
    return combined[-TAIL_LINES:]


def run_target(
    target: Target, command: list[str], out_dir: Path, timeout: float = DEFAULT_TIMEOUT
) -> TargetResult:
    out_dir.mkdir(parents=True, exist_ok=True)
    slug = _SAFE_RE.sub("-", target.label)
    report = out_dir / f"{slug}.json"
    started = time.monotonic()
    argv = [
        *command,
        target.scan,
        "--known-first-party",
        FIRST_PARTY,
        "--no-ansi",
        "--json-output",
        str(report),
    ]
    try:
        proc = subprocess.run(
            argv, cwd=target.cwd, text=True, capture_output=True, timeout=timeout, check=False
        )
    except subprocess.TimeoutExpired:
        return TargetResult(
            target, time.monotonic() - started, (f"{target.label}: TIMEOUT after {timeout:g}s",), 1
        )
    seconds = time.monotonic() - started
    raw: list[Any] = []
    if report.is_file():
        try:
            loaded = json.loads(report.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                raw = loaded
        except (OSError, json.JSONDecodeError):
            raw = []
    findings = _format_findings(target, raw)
    if proc.returncode != 0 and not findings:
        tail = _output_tail(proc.stdout, proc.stderr)
        detail = " | ".join(tail) if tail else "no diagnostics emitted"
        findings.append(f"{target.label}: deptry exited {proc.returncode}: {detail}")
    return TargetResult(target, seconds, tuple(findings), proc.returncode)


def _resolve_command(explicit: str | None) -> list[str] | None:
    if explicit:
        path = Path(explicit)
        return [str(path)] if path.is_file() else None
    command = tool("deptry")
    if command[0] == "uv" and shutil.which("uv") is None:
        return None
    return command


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--deptry", help="explicit deptry executable (default: .venv or uv run)")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    parser.add_argument("--verbose", "-v", action="store_true", help="per-target timings")
    args = parser.parse_args(argv)
    command = _resolve_command(args.deptry)
    if command is None:
        print("deptry: executable not found (run `uv sync --frozen`)", file=sys.stderr)
        return 2
    try:
        targets = discover_targets(args.root)
    except LayoutError as exc:
        print(f"deptry: {exc}", file=sys.stderr)
        return 1
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="msl-deptry.") as tmp:
        out_dir = Path(tmp)
        try:
            with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(targets))) as pool:
                results = list(
                    pool.map(lambda t: run_target(t, command, out_dir, args.timeout), targets)
                )
        except OSError as exc:
            print(f"deptry: cannot execute {command[0]}: {exc}", file=sys.stderr)
            return 2
    wall = time.monotonic() - started
    bad = [r for r in results if not r.ok]
    if args.verbose:
        for r in results:
            state = "ok" if r.ok else f"{len(r.findings)} finding(s)"
            print(f"  {r.target.label}: {state} ({r.seconds:.2f}s)")
    for r in bad:
        print("\n".join(r.findings))
    if bad:
        print(f"deptry: failed ({len(bad)}/{len(results)} targets, {wall:.2f}s)")
        return 1
    print(
        f"deptry: {len(results)} targets clean in {wall:.2f}s "
        f"(root src/ + {len(results) - 1} members, --known-first-party {FIRST_PARTY})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
