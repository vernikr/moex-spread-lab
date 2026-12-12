"""Architecture dependency tests."""

from __future__ import annotations

import ast
import re
import tempfile
import tomllib
import unittest
from collections.abc import Callable, Iterator
from functools import lru_cache
from pathlib import Path

DOMAIN_LAYERS = frozenset({"core", "data", "accounting", "strategies", "proof", "web", "remote"})


def derive_layer(key: str, *, repo_root: Path | None = None) -> str | None:
    if key in {"cli", "core.cli", "data.cli", "accounting.cli"}:
        return "cli"
    head = key.split(".", 1)[0]
    return head if head in DOMAIN_LAYERS else None


def iter_import_nodes(tree: ast.Module) -> Iterator[ast.Import | ast.ImportFrom]:
    stack: list[ast.AST] = list(tree.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            yield node
        stack.extend(
            child
            for child in ast.iter_child_nodes(node)
            if isinstance(child, (ast.stmt, ast.ExceptHandler, ast.match_case))
        )


def extract_msl_import_targets(node: ast.Import | ast.ImportFrom) -> list[str]:
    if isinstance(node, ast.ImportFrom):
        mod = node.module or ""
        if mod == "moex_spread_lab":
            return [alias.name for alias in node.names]
        if mod.startswith("moex_spread_lab."):
            return [mod.removeprefix("moex_spread_lab.")]
        return []
    return [
        alias.name.removeprefix("moex_spread_lab.")
        for alias in node.names
        if alias.name.startswith("moex_spread_lab.")
    ]


def check_test_file_layers(
    path: Path,
    repo_root: Path,
    pkg_layer: str,
    allowed: frozenset[str],
    *,
    parsed: tuple[str, ast.Module] | None = None,
) -> list[str]:
    tree = parsed[1] if parsed is not None else ast.parse(path.read_text(encoding="utf-8"))
    violations = []
    for node in iter_import_nodes(tree):
        for target in extract_msl_import_targets(node):
            layer = derive_layer(target)
            if layer is not None and layer not in allowed:
                violations.append(
                    f"{path.relative_to(repo_root)}:{node.lineno} ({pkg_layer}) -> "
                    f"moex_spread_lab.{target} ({layer})"
                )
    return violations


def check_package_test_layers(
    pkg_dir: Path,
    repo_root: Path,
    allowed_targets: dict[str, frozenset[str]],
    *,
    parsed_map: dict[Path, tuple[str, ast.Module]] | None = None,
) -> list[str]:
    if pkg_dir.name not in DOMAIN_LAYERS:
        return []
    return [
        v
        for path in sorted((pkg_dir / "tests").rglob("*.py"))
        for v in check_test_file_layers(
            path,
            repo_root,
            pkg_dir.name,
            allowed_targets[pkg_dir.name] | {"cli"},
            parsed=parsed_map.get(path) if parsed_map is not None else None,
        )
    ]


REPO_ROOT = Path(__file__).resolve().parents[3]
UMBRELLA_DIR = REPO_ROOT / "src" / "moex_spread_lab"
PACKAGES_DIR = REPO_ROOT / "packages"


_LAYERS_ORDER = ("core", "data", "accounting", "strategies", "proof", "web", "remote", "cli")
# Domain layers import lower layers; accounting excludes its data sibling.
# Workstation tooling depends on core only; CLI composes all providers.
ALLOWED_LAYER_TARGETS: dict[str, frozenset[str]] = {
    layer: frozenset(_LAYERS_ORDER[: i + 1]) for i, layer in enumerate(_LAYERS_ORDER)
}
ALLOWED_LAYER_TARGETS["accounting"] = frozenset({"core", "accounting"})
ALLOWED_LAYER_TARGETS["remote"] = frozenset({"core", "remote"})

# Single-pass parse cache: each workspace file is parsed once, then reused.
_PARSE_CACHE: dict[Path, tuple[str, ast.Module]] = {}
Edges = dict[str, set[tuple[str, int]]]


def _parse_file(path: Path) -> tuple[str, ast.Module]:
    cached = _PARSE_CACHE.get(path)
    if cached is not None:
        return cached
    source = path.read_text(encoding="utf-8")
    parsed = (source, ast.parse(source, filename=str(path)))
    if path.is_relative_to(REPO_ROOT):
        _PARSE_CACHE[path] = parsed
    return parsed


def _module_key(pkg_root: Path, file_path: Path) -> str | None:
    parts = list(file_path.relative_to(pkg_root).with_suffix("").parts)
    if parts == ["__init__"]:
        return None
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _discover_modules(repo_root: Path = REPO_ROOT) -> dict[str, Path]:
    discovered: dict[str, Path] = {}
    roots = [
        repo_root / "src" / "moex_spread_lab",
        *sorted((repo_root / "packages").glob("*/src/moex_spread_lab")),
    ]
    for root in roots:
        for path in sorted(root.rglob("*.py")):
            if (key := _module_key(root, path)) is not None:
                discovered[key] = path
    return discovered


def _layer_assignments(modules: dict[str, Path], repo_root: Path = REPO_ROOT) -> dict[str, str]:
    return {
        key: layer
        for key in modules
        if (layer := derive_layer(key, repo_root=repo_root)) is not None
    }


# Live mapping: filesystem-derived.
LAYER_ASSIGNMENTS: dict[str, str] = _layer_assignments(_discover_modules(), REPO_ROOT)


# A new strategy folder is classified and isolation-checked from disk.
STRATEGIES_SRC = PACKAGES_DIR / "strategies/src/moex_spread_lab/strategies"
SHARED_STRATEGY_INFRA = frozenset({"calendar", "pair_screener"})
STRATEGY_SUBPACKAGES = frozenset(
    path.name for path in STRATEGIES_SRC.glob("*") if path.is_dir() and path.name != "__pycache__"
)


def _absolute_candidates(module: str | None, alias: str | None) -> list[str] | None:
    full = module or alias or ""
    if not full.startswith("moex_spread_lab."):
        return None
    rel = full.removeprefix("moex_spread_lab.")
    if alias and module:
        return [f"{rel}.{alias}", rel]
    return [rel]


def _relative_prefix(key: str, is_init: bool, level: int) -> str | None:
    parts = key.split(".") if is_init else key.split(".")[:-1]
    up = level - 1
    if up > len(parts):
        return None
    return ".".join(parts[: len(parts) - up] if up else parts)


def _relative_candidates(
    key: str, is_init: bool, level: int, module: str | None, alias: str | None
) -> list[str] | None:
    prefix = _relative_prefix(key, is_init, level)
    if prefix is None:
        return None
    if module:
        rel = f"{prefix}.{module}" if prefix else module
        if alias and alias != "*":
            return [f"{rel}.{alias}", rel]
        return [rel]
    if alias and alias != "*":
        return [f"{prefix}.{alias}" if prefix else alias]
    return [prefix] if prefix else []


def _probe_known(
    candidates: list[str], known: set[str], key: str, aliases: dict[str, str]
) -> set[str]:
    results: set[str] = set()
    for probe in candidates:
        while probe:
            if probe in known and probe != key:
                results.add(probe)
                break
            if "." not in probe:
                break
            probe = probe.rsplit(".", 1)[0]
    return results


def _resolve_internal_target(
    key: str,
    is_init: bool,
    level: int,
    module: str | None,
    alias: str | None,
    known: set[str],
    *,
    aliases: dict[str, str] | None = None,
) -> set[str]:
    if level == 0:
        candidates = _absolute_candidates(module, alias)
    else:
        candidates = _relative_candidates(key, is_init, level, module, alias)
    if candidates is None:
        return set()
    return _probe_known(candidates, known, key, aliases or {})


def _edges_for_tree(
    name: str, is_init: bool, tree: ast.Module, known: set[str], aliases: dict[str, str]
) -> set[tuple[str, int]]:
    edges: set[tuple[str, int]] = set()
    for node in iter_import_nodes(tree):
        level = node.level if isinstance(node, ast.ImportFrom) else 0
        module = node.module if isinstance(node, ast.ImportFrom) else None
        for alias in node.names:
            for tgt in _resolve_internal_target(
                name, is_init, level, module, alias.name, known, aliases=aliases
            ):
                edges.add((tgt, node.lineno))
    return edges


def _build_import_graph(modules: dict[str, Path], *, repo_root: Path = REPO_ROOT) -> Edges:
    known = set(modules)
    aliases: dict[str, str] = {}
    edges: Edges = {}
    for name, path in modules.items():
        _, tree = _parse_file(path)
        edges[name] = _edges_for_tree(name, path.name == "__init__.py", tree, known, aliases)
    return edges


@lru_cache(maxsize=1)
def _workspace_analysis() -> tuple[dict[str, Path], Edges]:
    modules = _discover_modules(REPO_ROOT)
    return modules, _build_import_graph(modules, repo_root=REPO_ROOT)


def _find_cycles(adjacency: dict[str, set[str]]) -> list[list[str]]:
    """Return import cycles as DFS stack slices (a back edge closes a cycle)."""
    cycles: list[list[str]] = []
    state: dict[str, int] = {}
    stack: list[str] = []

    def visit(node: str) -> None:
        state[node] = 1
        stack.append(node)
        for nb in sorted(adjacency[node]):
            if state.get(nb) == 1:
                cycles.append(stack[stack.index(nb) :])
            elif nb not in state:
                visit(nb)
        stack.pop()
        state[node] = 2

    for mod in sorted(adjacency):
        if mod not in state:
            visit(mod)
    return cycles


def _edge_violations(edges: Edges, verdict: Callable[[str, str], str | None]) -> list[str]:
    """Collect ``verdict(src, dst)`` messages over every import edge, in source order."""
    return [
        f"{src}:{lineno} {message}"
        for src, targets in sorted(edges.items())
        for dst, lineno in sorted(targets, key=lambda item: (item[1], item[0]))
        if (message := verdict(src, dst)) is not None
    ]


def _strategy_isolation_violations(edges: Edges, plugins: frozenset[str]) -> list[str]:
    shared = {"strategies", "strategies.base", "strategies.calendar_eval", "strategies.pair_data"}
    shared_by_strategy = {
        "calendar_ruonia": {"strategies.calendar_support", "strategies.parameter_validation"},
        "calendar_zscore": {"strategies.calendar_support", "strategies.parameter_validation"},
        "funding_carry": {
            "strategies.intent_validation",
            "strategies.parameter_validation",
            "strategies.pair_plugin_base",
        },
        "pair_mean_reversion": {
            "strategies.fills",
            "strategies.pair_plugin_base",
            "strategies.parameter_validation",
        },
        "pair_screener": {
            "strategies.fills",
            "strategies.intent_validation",
            "strategies.parameter_validation",
        },
    }

    def verdict(src: str, dst: str) -> str | None:
        parts = src.split(".")
        if parts[0] != "strategies" or len(parts) < 2 or parts[1] not in plugins:
            return None
        own = f"strategies.{parts[1]}"
        allowed = dst.startswith(("core", "data", "accounting", f"{own}.")) or dst in (
            shared | shared_by_strategy.get(parts[1], set())
        )
        return None if allowed or dst == own else f"-> {dst}"

    return _edge_violations(edges, verdict)


def _sibling_violations(edges: Edges, layers: dict[str, str]) -> list[str]:
    def verdict_for(pkg: str) -> Callable[[str, str], str | None]:
        def verdict(src: str, dst: str) -> str | None:
            if (src == pkg or src.startswith(f"{pkg}.")) and layers[dst] not in {"core", pkg}:
                return f"({pkg}) -> {dst} ({layers[dst]})"
            return None

        return verdict

    return [v for pkg in ("data", "accounting") for v in _edge_violations(edges, verdict_for(pkg))]


_DIST_NAME_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")


def declared_workspace_domains(pyproject: Path) -> set[str]:
    """Direct ``msl-<domain>`` edges declared by one distribution's ``pyproject.toml``."""
    with pyproject.open("rb") as handle:
        raw = tomllib.load(handle).get("project", {}).get("dependencies", [])
    domains: set[str] = set()
    for dep in raw:
        match = _DIST_NAME_RE.match(dep)
        if match is None:
            continue
        normalized = re.sub(r"[-_.]+", "-", match.group(1)).lower()
        if normalized.startswith("msl-"):
            domains.add(normalized[4:])
    return domains


def workspace_declared_domains(repo_root: Path = REPO_ROOT) -> dict[str, set[str]]:
    declared = {"root": declared_workspace_domains(repo_root / "pyproject.toml")}
    for pyproject in sorted((repo_root / "packages").glob("*/pyproject.toml")):
        declared[pyproject.parent.name] = declared_workspace_domains(pyproject)
    return declared


def _distribution_owner(path: Path, repo_root: Path) -> str:
    rel = path.relative_to(repo_root).parts
    return rel[1] if len(rel) > 2 and rel[0] == "packages" else "root"


def direct_declaration_violations(
    modules: dict[str, Path],
    edges: Edges,
    declared: dict[str, set[str]],
    *,
    repo_root: Path = REPO_ROOT,
) -> list[str]:
    """Production direct imports must be direct ``msl-*`` deps, not transitive-only (#600).

    Package tests run in the synced workspace venv and stay governed by
    ``check_package_test_layers``; standalone runtime wheels need their own direct edges.
    """

    def verdict(src: str, dst: str) -> str | None:
        target = dst.split(".", 1)[0]
        if target not in DOMAIN_LAYERS:
            return None
        owner = _distribution_owner(modules[src], repo_root)
        if target == owner or target in declared.get(owner, set()):
            return None
        manifest = "pyproject.toml" if owner == "root" else f"packages/{owner}/pyproject.toml"
        return f"({owner}) -> moex_spread_lab.{target} not declared in {manifest}"

    return _edge_violations(edges, verdict)


def _adjacency(edges: Edges) -> dict[str, set[str]]:
    return {src: {dst for dst, _ in targets} for src, targets in edges.items()}


def _layer_violations(edges: Edges, layers: dict[str, str]) -> list[str]:
    def verdict(src: str, dst: str) -> str | None:
        if layers[dst] in ALLOWED_LAYER_TARGETS[layers[src]]:
            return None
        return f"({layers[src]}) -> {dst} ({layers[dst]})"

    return _edge_violations(edges, verdict)


# In-memory drop-in probe: overlay on the cached graph, no copy/subprocess.
_PROBE_KEY = "strategies.probe_demo.plugin"
_PROBE_PATH = Path("strategies/probe_demo/plugin.py")
_PROBE_CLEAN = (
    "from moex_spread_lab.core.contracts import StrategyPlugin\n"
    "from moex_spread_lab.core.universe import CALENDAR_UNIVERSE\n"
)
_PROBE_CROSS = (
    _PROBE_CLEAN
    + "from moex_spread_lab.strategies.funding_carry.plugin import FundingCarryPlugin\n"
)


def _probe_analysis(plugin_source: str) -> tuple[Edges, dict[str, str]]:
    modules, base_edges = _workspace_analysis()
    overlay = dict(modules)
    overlay[_PROBE_KEY] = _PROBE_PATH
    edges = {name: set(targets) for name, targets in base_edges.items()}
    tree = ast.parse(plugin_source, filename=str(_PROBE_PATH))
    aliases: dict[str, str] = {}
    edges[_PROBE_KEY] = _edges_for_tree(_PROBE_KEY, False, tree, set(overlay), aliases)
    return edges, _layer_assignments(overlay, REPO_ROOT)


def _probe_plugins() -> frozenset[str]:
    return (STRATEGY_SUBPACKAGES | {"probe_demo"}) - SHARED_STRATEGY_INFRA


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class ArchitectureDagTests(unittest.TestCase):
    def _assert_clean(self, violations: list[str], label: str) -> None:
        self.assertFalse(violations, f"{label}:\n  " + "\n  ".join(violations))

    def test_every_package_module_has_explicit_layer_assignment(self) -> None:
        modules, _ = _workspace_analysis()
        unclassified = sorted(set(modules) - set(LAYER_ASSIGNMENTS))
        stale = sorted(set(LAYER_ASSIGNMENTS) - set(modules))
        self.assertEqual(unclassified, [], f"Unclassified modules: {unclassified}")
        self.assertEqual(stale, [])

    def test_zero_import_cycles_including_lazy_imports(self) -> None:
        _, edges = _workspace_analysis()
        cycles = _find_cycles(_adjacency(edges))
        self.assertEqual(cycles, [], f"Internal import cycles detected: {cycles}")

    def test_strict_layer_dependency_dag(self) -> None:
        _, edges = _workspace_analysis()
        self._assert_clean(_layer_violations(edges, LAYER_ASSIGNMENTS), "Cross-layer DAG")

    def test_extracted_packages_do_not_import_umbrella_modules(self) -> None:
        _, edges = _workspace_analysis()
        roots = set(DOMAIN_LAYERS)
        prefixes = tuple(f"{r}." for r in roots)

        def in_packages(name: str) -> bool:
            return name in roots or name.startswith(prefixes)

        def verdict(src: str, dst: str) -> str | None:
            if in_packages(src) and not in_packages(dst):
                return f"-> {dst} (umbrella import forbidden)"
            return None

        self._assert_clean(_edge_violations(edges, verdict), "Umbrella imports forbidden")

    def test_frontend_es_module_import_dag_is_acyclic(self) -> None:
        js_dir = PACKAGES_DIR / "web" / "src" / "moex_spread_lab" / "web" / "static" / "js"
        js_files = sorted(js_dir.glob("*.js"))
        self.assertGreaterEqual(len(js_files), 9)
        known = {p.name for p in js_files}
        adjacency: dict[str, set[str]] = {name: set() for name in known}
        import_re = re.compile(r"""(?:from|import)\s+['"]([^'"]+)['"]""")
        for path in js_files:
            for target in import_re.findall(path.read_text(encoding="utf-8")):
                self.assertTrue(target.startswith("./") and target.endswith(".js"))
                dep = target.removeprefix("./")
                self.assertIn(dep, known)
                adjacency[path.name].add(dep)
        cycles = _find_cycles(adjacency)
        self.assertEqual(cycles, [], f"Frontend ES module import cycles: {cycles}")

    def test_strategy_plugin_subfolders_are_strictly_isolated(self) -> None:
        _, edges = _workspace_analysis()
        plugins = STRATEGY_SUBPACKAGES - SHARED_STRATEGY_INFRA
        self._assert_clean(
            _strategy_isolation_violations(edges, plugins), "Cross-strategy subfolder imports"
        )

    def test_data_and_accounting_siblings_are_strictly_isolated(self) -> None:
        _, edges = _workspace_analysis()
        self._assert_clean(
            _sibling_violations(edges, LAYER_ASSIGNMENTS), "Sibling Layer 1 isolation broken"
        )

    def test_production_direct_imports_are_declared_workspace_dependencies(self) -> None:
        modules, edges = _workspace_analysis()
        self._assert_clean(
            direct_declaration_violations(modules, edges, workspace_declared_domains()),
            "Direct production imports missing direct msl-* declarations",
        )

    def test_direct_declaration_gate_rejects_transitive_only_import(self) -> None:
        modules, edges = _workspace_analysis()
        declared = workspace_declared_domains()
        self.assertIn("data", declared["proof"])
        broken = {owner: set(domains) for owner, domains in declared.items()}
        broken["proof"].discard("data")
        violations = direct_declaration_violations(modules, edges, broken)
        self.assertTrue(violations)
        self.assertIn(
            "(proof) -> moex_spread_lab.data not declared in packages/proof/pyproject.toml",
            violations[0],
        )
        web_server = REPO_ROOT / "packages/web/src/moex_spread_lab/web/server.py"
        synthetic = direct_declaration_violations(
            {"web.server": web_server},
            {"web.server": {("data.lake.io", 25), ("web.dispatch", 26), ("core.w0", 27)}},
            {"web": {"core", "proof"}},
        )
        self.assertEqual(
            synthetic,
            [
                "web.server:25 (web) -> moex_spread_lab.data not declared in "
                "packages/web/pyproject.toml"
            ],
        )

    def test_no_root_compatibility_modules(self) -> None:
        self.assertEqual({p.name for p in UMBRELLA_DIR.glob("*.py")}, {"__init__.py", "cli.py"})

    def test_package_tests_do_not_import_upward_layers(self) -> None:
        parsed_map = {p: _parse_file(p) for p in sorted(PACKAGES_DIR.glob("*/tests/**/*.py"))}
        violations = [
            v
            for pkg_dir in sorted(PACKAGES_DIR.glob("*"))
            for v in check_package_test_layers(
                pkg_dir, REPO_ROOT, ALLOWED_LAYER_TARGETS, parsed_map=parsed_map
            )
        ]
        self._assert_clean(violations, "Package test-layer upward import violations")

    def test_upward_test_import_gate_rejects_upward_imports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "packages/data/tests/test_sample.py"
            _write(path, "from moex_spread_lab.web import server\n")
            (violation,) = check_test_file_layers(path, root, "data", ALLOWED_LAYER_TARGETS["data"])
            self.assertIn("moex_spread_lab.web (web)", violation)
            _write(path, "from moex_spread_lab.core import w0\n")
            self.assertEqual(
                check_test_file_layers(path, root, "data", ALLOWED_LAYER_TARGETS["data"]), []
            )

    def test_drop_in_strategy_folder_is_classified_and_isolation_checked(self) -> None:
        edges, layers = _probe_analysis(_PROBE_CLEAN)
        self.assertIn(_PROBE_KEY, layers)
        self.assertEqual(_strategy_isolation_violations(edges, _probe_plugins()), [])
        self.assertEqual(_layer_violations(edges, layers), [])
        self.assertEqual(_find_cycles(_adjacency(edges)), [])
        edges, _ = _probe_analysis(_PROBE_CROSS)
        violations = _strategy_isolation_violations(edges, _probe_plugins())
        self.assertIn("funding_carry.plugin", "\n".join(violations) or "no violation reported")


if __name__ == "__main__":
    unittest.main()
