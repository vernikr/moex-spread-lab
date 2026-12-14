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
from unittest.mock import patch

from moex_spread_lab.core.settings import save_settings
from moex_spread_lab.proof.proof_search import research_run
from moex_spread_lab.proof.service import ProofService
from proof_fixtures import fixture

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
# #450 inherited Optuna's multivariate default. #539 intentionally replaces its
# sampler trajectory with Rustuna; the current golden pins the new deterministic path.
# #416: evaluation policy bumps to annual-excess.v2 (TWR + matched-LQDT excess).
# Verified: when D_t == 0 everywhere in this cohort, NUMERIC_DIGEST stays identical
# once the historical annual-excess.v1 policy id is projected.
# Re-recorded for #508: entry_volume_cap_percent (5% default) caps every entry quantity
# to 5% of the fill bar's reference volume. Trade sizes, cash paths and aggregates moved
# wholesale in both the legacy (annual-excess.v1 projection) and current modes.
# Re-recorded for the completed #508 architecture: persistent signals now emit overlapping
# intents, while zero-volume priced rows remain in signal, split, mark, and funding history.
# Re-recorded for #506 Wave 4 (#527): the TWR accumulation moved from frexp mantissa/exponent
# (with its round(mant, 15) quantization) to a single log sum (annualize_twr quantizes
# log_factor at 15 decimals instead). Diff review: the only moved members are rank_score /
# utility / by_window_pp of plateau neighbours and legacy candidates, each by exactly one
# 9-decimal grid step (+1.0e-09) from a ~1e-13 pp underlying change; winners, parameters,
# trade indices/quantities and money amounts are unchanged. Owner allowance p.3 (0.01).
# Platform-independent: floats rounded to 9 decimals, generated ids replaced.
# Re-recorded for #499: every proof now sizes from free capital, so this cohort's
# quantities, cash paths and aggregates moved wholesale; the fixed-quantity mode and
# its unit accounts are gone, which is exactly the change these digests must record.
# Re-recorded for #478: exit_z is drawn from a static range and projected below entry_z.
# Re-recorded for #508: entry_volume_cap_percent caps every entry quantity to 5% of the
# fill bar's reference volume; persistent overlapping intents and volume-independent
# priced signal/split/mark/funding history are part of this numeric golden.
# Re-recorded for #602 Slice 1: ResearchSettings gains liquidity_period (full) and
# liquidity_timeframe (global) with schema research-settings.v4. Verified: stripping
# those two keys and projecting v4 -> v3 reproduces the previous digest exactly, so
# every trade, aggregate and selected parameter is unchanged; only run identity moved.
# Re-recorded for #602 review: validation results now also report annualized return over
# the whole liquid window [L, R] (annualized_returns()["window"]). Verified: removing that
# single additive key reproduces the previous digest exactly; no trade or selection moved.
# Re-recorded for #658: the calendar 100-contract volume threshold is removed (liquidity
# is the bar volume as is). Verified against df83e991: the normalized payload differs only in the
# retired window labels liquidity_gate, liquidity_gate_unit, liquidity_rule, min_daily_volume_rule
# and liquidity_volume_label; every trade, aggregate and selected parameter is unchanged.
# Re-recorded for #663: pair/calendar mean-reversion search includes expanding window 0 and
# signed exit_z values, changing the static TPE trial space and its selected cohort parameters.
NUMERIC_DIGEST = "9a4daedb7b0432e2dbcb375d549508a18b82c9b987acabb4e7acc065eb2fc53f"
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


def test_rustuna_cohort_payload_is_pinned_on_every_platform(tmp_path):
    """Pin the migrated sampler output while independent gates cover financial parity."""
    result, events = _run_mixed_cohort(tmp_path)
    numeric = _canonical(_numeric_form(result)).replace(str(tmp_path), "$ROOT")
    assert hashlib.sha256(numeric.encode()).hexdigest() == NUMERIC_DIGEST, (
        "the Rustuna search result changed; re-record only with a justified migration review"
    )
    assert {event["stage"] for event in events} >= {"prepare", "search", "report", "plateau"}


def test_mixed_cohort_identity_is_reproducible_within_a_process(tmp_path):
    """Identity guard: identical inputs give an identical payload and identical ids.

    Bit-exact digests are recorded numerically only. Since #499 every member is sized
    from free capital, so its identity hashes aggregates that are not bit-reproducible
    run to run; the numeric golden above still pins the numbers to 9 decimals.
    """
    first, _ = _run_mixed_cohort(tmp_path / "first")
    second, _ = _run_mixed_cohort(tmp_path / "second")
    left = _canonical(_numeric_form(first)).replace(str(tmp_path / "first"), "$ROOT")
    right = _canonical(_numeric_form(second)).replace(str(tmp_path / "second"), "$ROOT")
    assert left == right
    assert len(first["run_id"]) == 16
    assert all(len(member["run_id"]) == 16 for member in first["group"]["members"])
