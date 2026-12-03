"""Full proof-search snapshot captured before the cohort-preparation decomposition.

Synthetic inputs only. It is not a claim about market data or executable returns.

The payload is pinned twice, on purpose:

* **byte-exact**, on the platform the golden was recorded on — the strictest guard;
* **numerically**, everywhere — every float rounded to 9 decimals and every generated
  ``*run_id`` replaced by a placeholder before hashing.

The second form exists because float arithmetic is not bit-reproducible across platforms:
macOS and Linux disagree in the last bits of a handful of aggregates (``2.9e-17``-scale),
which is enough to move a byte-exact digest and every ``run_id`` derived from those
numbers. The rounded form agrees byte for byte on both, so a real regression still fails
everywhere while the platform's last-bit noise does not.
"""

import hashlib
import json
import platform
from unittest.mock import patch

import optuna
import pytest

from moex_spread_lab.core.settings import save_settings
from moex_spread_lab.core.w0 import run_id
from moex_spread_lab.proof.proof_search import research_run
from moex_spread_lab.proof.service import ProofService
from proof_fixtures import fixture

# Recorded on CPython 3.12 / Linux (CI). Byte-exact only there; see the module docstring.
BYTE_EXACT_PLATFORM = "Linux"
# Re-recorded with the shared shortfall tolerance (refs #273, #297): the daily cash walk
# no longer grows a sub-tolerance negative balance, so the last bits of this payload moved
# while the platform-independent NUMERIC_DIGEST below stayed identical.
# Re-recorded again for #272: evaluation metadata now carries effective_validation_percent,
# which is part of the hashed payload (NUMERIC_DIGEST moved with it).
# Re-recorded again for #318: ResearchSettings.metadata() now embeds the
# research-settings.v1 schema marker (self-describing run identities). Verified: with the
# marker stripped the pipeline reproduces the previous hashes exactly, so this move is
# caused solely by the schema key.
# Re-recorded again for #344: simulate_marked_ledger now closes same-bar terminal
# calendar trades on the entry bar instead of skipping exit costs; verified diff is
# isolated to trial 7 SRH3/SRM3 (-7.417343105 -> -7.650809905 pp).
# Re-recorded again for #334: fixed-size calendar account_trades and simulate_marked_ledger
# now price next_open tariffs, margins, and exit marks at causal open leg quotes and
# fill_point instead of same-day EOD closes; verified diff is isolated to SRH3/SRM3
# window 0 while pair window 1 is unchanged to 9 decimals.
# Re-recorded for #392: owner-approved 10% larger-leg margin changes sizing, cash paths and method metadata.
# Re-recorded for #413: retired proof V/C verdict and failed-screen metadata removed.
# Baseline/current normalized payloads are identical after stripping only those retired keys.
# Re-recorded for #413: research-settings.v2 removes the retired waiver preferences.
# Baseline/current normalized results differ only in those fields and the schema marker.
# #434 adds only compact member readings. Keep the previous financial payload pinned
# as well: removing that additive field reproduces all previous hashes exactly.
# #439/#440 record search-only configuration; the pinned legacy fixture explicitly
# supplies its historical 40 trials and initial point. Removing additive metadata
# and compact readings retains all exact legacy financial/numeric hashes below.
# #446/#447: Optuna 5.1 and additive bounds/warmup metadata update current identities.
# Historical warmup=8 and test-only independent TPE preserve legacy financial payload exactly;
# legacy projection normalizes only library version plus previously additive metadata.
# #450: inherit Optuna multivariate default; current search proposals/winners may change.
# Legacy digests below remain tested through an explicitly historical test-only sampler.
# #416: evaluation policy bumps to annual-excess.v2 (TWR + matched-LQDT excess).
# Verified: when D_t == 0 everywhere in this cohort, NUMERIC_DIGEST and all legacy
# digests stay bit-identical once historical annual-excess.v1 policy id is projected.
LEGACY_RUN_ID = "124891b636e16722"
LEGACY_DIGEST = "a8bb3cbce0e902eaebae8e05307f545153b0b5a1119e1c03ce9906bb58653b1c"
LEGACY_NUMERIC_DIGEST = "b92ef3b6c5a1a0f804fc22e9ef1a210837b27f354d7029e767ef3d77df252233"
BYTE_EXACT_RUN_ID = "194e90815dd8823c"
BYTE_EXACT_DIGEST = "8c8a61f0059859d9f9e717de5a736575586dd677a4211b45d0e72f2f03c2dade"
# Platform-independent: floats rounded to 9 decimals, generated ids replaced.
NUMERIC_DIGEST = "9d61c3ca6c9388b33f54ffda817f93dabfeb50e46218a28877789f3c438bd54f"
ROUND_DIGITS = 9


def _canonical(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _numeric_form(value):
    """Rounded floats and placeholdered ids: the part of the payload every platform shares."""
    if isinstance(value, dict):
        return {
            key: (
                "<run-id>"
                if key.endswith("run_id") and isinstance(item, str)
                else _numeric_form(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_numeric_form(item) for item in value]
    if isinstance(value, float):
        return round(value, ROUND_DIGITS)
    return value


def _run_mixed_cohort(tmp_path) -> tuple[dict, list[dict]]:
    """Run the pinned mixed-cohort search on the synthetic fixture; return its events too."""
    fixture(tmp_path)
    # Preserve the original byte-exact legacy fixture for this historical characterization.
    # Freshness behavior is exercised separately by the ISS cache contract tests.
    for directory in ("carry-history-cache", "spread-history-cache"):
        for path in (tmp_path / "data" / directory).glob("*.json"):
            doc = json.loads(path.read_text())
            doc.pop("cached_at", None)
            path.write_text(json.dumps(doc))
    save_settings(
        tmp_path,
        {
            "random_seed": 41,
            "validation_percent": 25,
            "optuna_trials": 40,
            "optuna_startup_trials": 8,
            "search_start_parameters": {
                "mean_reversion": {"lookback": 10, "entry_z": 1.5, "exit_z": 0.5}
            },
        },
    )
    request = {
        "universe": "pair_screen",
        "pair": "CNYRUBF/CRZ6",
        "strategy": "mean_reversion",
        "parameters": {"lookback": 10, "entry_z": 1.5, "exit_z": 0.5},
        "targets": [
            {"universe": "pair_screen", "pair": "CNYRUBF/CRZ6"},
            {"universe": "calendar_native", "asset": "SR", "pair": "SRH3/SRM3"},
        ],
    }
    events: list[dict] = []
    with (
        patch.dict("os.environ", {"MOEX_PROOF_WORKERS": "1", "MOEX_OFFLINE_ONLY": "1"}),
        patch("moex_spread_lab.data.iss.iss_http.cache_page_is_eligible", return_value=True),
    ):
        service = ProofService(tmp_path)
        try:
            result = research_run(service, request, optimize=True, on_progress=events.append)
        finally:
            service.close()
    return result, events


def _run_legacy_cohort(tmp_path):
    """Historical independent sampler is a test-only financial characterization."""
    sampler = optuna.samplers.TPESampler
    with (
        patch.object(
            optuna.samplers,
            "TPESampler",
            side_effect=lambda **kw: sampler(**kw, multivariate=False),
        ),
        patch("moex_spread_lab.proof.proof_kernel.METHOD", "annual-excess.v1"),
    ):
        return _run_mixed_cohort(tmp_path)


def _legacy_projection(result):
    projected = json.loads(json.dumps(result))
    for member in projected["group"]["members"]:
        member.pop("window_reading")
    projected.pop("run_id")
    projected.pop("search_configuration", None)
    projected["library_version"] = "4.9.0"
    return {**projected, "run_id": run_id(projected)}


def test_mixed_cohort_payload_is_unchanged_on_every_platform(tmp_path):
    """The regression guard: same numbers, same stages, wherever the suite runs."""
    result, events = _run_mixed_cohort(tmp_path)
    legacy_root = tmp_path / "legacy"
    legacy, _ = _run_legacy_cohort(legacy_root)
    old = _canonical(_numeric_form(_legacy_projection(legacy))).replace(str(legacy_root), "$ROOT")
    assert hashlib.sha256(old.encode()).hexdigest() == LEGACY_NUMERIC_DIGEST
    numeric = _canonical(_numeric_form(result)).replace(str(tmp_path), "$ROOT")
    assert hashlib.sha256(numeric.encode()).hexdigest() == NUMERIC_DIGEST, (
        "the search result changed; re-record NUMERIC_DIGEST only with a justified plan deviation"
    )
    assert {event["stage"] for event in events} >= {"prepare", "search", "report", "plateau"}


@pytest.mark.skipif(
    platform.system() != BYTE_EXACT_PLATFORM,
    reason=(
        f"byte-exact golden recorded on {BYTE_EXACT_PLATFORM}; "
        "the numeric golden covers this platform"
    ),
)
def test_mixed_cohort_full_payload_and_run_id_before_decomposition(tmp_path):
    """The strictest guard, on the platform its golden was recorded on."""
    result, _ = _run_mixed_cohort(tmp_path)
    legacy_root = tmp_path / "legacy"
    legacy, _ = _run_legacy_cohort(legacy_root)
    projected = _legacy_projection(legacy)
    assert projected["run_id"] == LEGACY_RUN_ID
    assert (
        hashlib.sha256(
            _canonical(projected).replace(str(legacy_root), "$ROOT").encode()
        ).hexdigest()
        == LEGACY_DIGEST
    )
    canonical = _canonical(result).replace(str(tmp_path), "$ROOT")
    assert result["run_id"] == BYTE_EXACT_RUN_ID
    assert hashlib.sha256(canonical.encode()).hexdigest() == BYTE_EXACT_DIGEST
