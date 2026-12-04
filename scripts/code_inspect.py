#!/usr/bin/env python3
"""Compact source inspection: outline and fast edit checks."""

import argparse
import ast
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.code_health_gate import _complexipy_executable, _complexipy_run
from scripts.code_health_gate_common import POLICY, GateError, _budget_for, _file_metrics, tool

ROOT = Path(__file__).resolve().parents[1]
# Size budgets, the token estimator, the complexity metric (complexipy cognitive
# complexity) and its ceiling are the gate's own policy (TD-1 #152, TD-6 #158, #488):
# the inner-loop helper must never disagree with it.
MAX_COMPLEXITY = int(POLICY["max_cognitive_complexity"])
SIZE_MEASURES = ("loc", "tokens")


def _path(value: str) -> Path:
    path = Path(value)
    return (path if path.is_absolute() else ROOT / path).resolve()


def _relative_key(path: Path) -> str:
    return path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else path.as_posix()


def _band(relative: str, metrics: dict[str, int]) -> tuple[str, str, dict[str, int]]:
    archetype, budget = _budget_for(relative)
    band = "green"
    for measure in SIZE_MEASURES:
        hard = budget.get(f"hard_{measure}")
        if hard is None:
            continue
        if metrics[measure] > hard:
            return archetype, "over-hard", budget
        if metrics[measure] > budget[f"soft_{measure}"]:
            band = "advisory"
    return archetype, band, budget


def _measure_text(measure: str, value: int, budget: dict[str, int]) -> str:
    hard = budget.get(f"hard_{measure}")
    if hard is None:
        return f"{measure}={value} (not budgeted)"
    return f"{measure}={value} (soft {budget[f'soft_{measure}']}, hard {hard})"


def _budget_text(path: Path) -> tuple[str, str]:
    metrics = _file_metrics(path)
    archetype, band, budget = _band(_relative_key(path), metrics)
    sizes = " ".join(_measure_text(name, metrics[name], budget) for name in SIZE_MEASURES)
    return band, f"archetype={archetype} band={band} {sizes}"


def _cognitive_scores(path: Path) -> dict[str, int]:
    """Cognitive complexity per `function` / `Class::method`, exactly as the gate scores it.

    The gate (`code_health_gate._run_complexipy`) enforces complexipy's cognitive
    score against `max_cognitive_complexity`; a McCabe count here would flag valid
    files and miss real offenders (#488). Nested functions fold into their parent,
    as in complexipy.
    """
    executable = _complexipy_executable()
    with tempfile.TemporaryDirectory(prefix="msl-inspect-") as directory:
        findings = _complexipy_run(executable, [path], directory)
    scores: dict[str, int] = {}
    for finding in findings:
        name = str(finding.get("function_name") or "<module>")
        scores[name] = max(scores.get(name, 0), int(finding["complexity"]))
    return scores


def _qualified_names(tree: ast.AST) -> dict[ast.AST, str]:
    """complexipy's names for top-level functions and class methods (nested ones fold)."""
    names: dict[ast.AST, str] = {}
    body = tree.body if isinstance(tree, ast.Module) else []
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names[node] = node.name
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    names[item] = f"{node.name}::{item.name}"
    return names


def _function_nodes(tree: ast.AST) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    return [
        node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]


def outline(path: Path) -> int:
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))
    lines = source.splitlines()
    imports = sorted(
        (
            f"{node.lineno}: import {', '.join(alias.name for alias in node.names)}"
            if isinstance(node, ast.Import)
            else f"{node.lineno}: from {'.' * node.level}{node.module or ''} import ..."
            for node in ast.walk(tree)
            if isinstance(node, (ast.Import, ast.ImportFrom))
        ),
        key=lambda item: int(item.split(":", 1)[0]),
    )
    print(f"{path.relative_to(ROOT) if path.is_relative_to(ROOT) else path}")
    print(f"{_budget_text(path)[1]} bytes={len(source.encode('utf-8'))} total_lines={len(lines)}")
    print("Imports:")
    for item in imports:
        print(f"  {item}")
    print("Definitions:")
    functions = _function_nodes(tree)
    scores, names = _cognitive_scores(path), _qualified_names(tree)
    for node in sorted(functions, key=lambda item: (item.lineno, item.name)):
        end = node.end_lineno or node.lineno
        prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
        args = ast.unparse(node.args)
        name = names.get(node)
        score = "nested" if name is None else f"cognitive {scores.get(name, 0)}"
        print(f"  {node.lineno}-{end}: {prefix} {node.name}({args}) [{score}]")
    for node in sorted(
        (node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)),
        key=lambda item: item.lineno,
    ):
        print(f"  {node.lineno}-{node.end_lineno or node.lineno}: class {node.name}")
    return 0


def _run(label: str, command: list[str]) -> bool:
    try:
        result = subprocess.run(command, cwd=ROOT, check=False, text=True)
    except OSError as exc:
        print(f"{label}: unavailable ({exc})")
        return False
    print(f"{label}: {'PASS' if result.returncode == 0 else 'FAIL'}")
    return result.returncode == 0


def _check_file(path: Path, *, strict_limits: bool) -> tuple[bool, bool]:
    if not path.is_file():
        print(f"missing file: {path}")
        return False, False
    try:
        band, summary = _budget_text(path)
        complexities: dict[str, int] = {}
        if path.suffix == ".py":
            ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            complexities = _cognitive_scores(path)
    except (GateError, OSError, UnicodeError, SyntaxError) as exc:
        print(f"parse: {path}: {exc}")
        return False, False
    offenders = [
        f"{name}={value}" for name, value in complexities.items() if value > MAX_COMPLEXITY
    ]
    # Advisory band never fails; only hard ceilings do (like the gate).
    over = band == "over-hard" or bool(offenders)
    status = "FAIL" if strict_limits and over else "WARN" if over else "PASS"
    print(f"{_relative_key(path)}: {status} {summary}")
    for item in offenders:
        print(f"  cognitive complexity ceiling {MAX_COMPLEXITY}: {item}")
    return not (strict_limits and over), True


def _run_file_checks(paths: list[Path]) -> bool:
    arguments = [
        str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path) for path in paths
    ]
    results = (
        _run("ruff check", [*tool("ruff"), "check", *arguments]),
        _run("ruff format", [*tool("ruff"), "format", "--check", *arguments]),
        _run("basedpyright", [sys.executable, "scripts/typecheck_workspace.py", *arguments]),
    )
    return all(results)


def check(paths: list[Path], *, strict_limits: bool, metrics_only: bool) -> int:
    if not paths:
        print("inspect check: pass at least one file")
        return 2
    success = True
    valid: list[Path] = []
    for path in paths:
        file_success, is_valid = _check_file(path, strict_limits=strict_limits)
        success &= file_success
        if is_valid:
            valid.append(path)
    if not metrics_only and valid:
        success &= _run_file_checks(valid)
    return 0 if success else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    outline_parser = sub.add_parser(
        "outline", help="imports, definitions, ranges and cognitive complexity"
    )
    outline_parser.add_argument("file")
    check_parser = sub.add_parser(
        "check", help="fast lint, format, token/LOC/complexity and type checks"
    )
    check_parser.add_argument("files", nargs="+")
    check_parser.add_argument(
        "--strict-limits", action="store_true", help="fail over the gate's hard ceilings"
    )
    check_parser.add_argument("--metrics-only", action="store_true", help="skip external tools")
    args = parser.parse_args(argv)
    try:
        if args.command == "outline":
            return outline(_path(args.file))
        return check(
            [_path(value) for value in args.files],
            strict_limits=args.strict_limits,
            metrics_only=args.metrics_only,
        )
    except (GateError, OSError, UnicodeError, SyntaxError) as exc:
        print(f"inspect: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
