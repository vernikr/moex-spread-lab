"""Invalid search settings reject atomically at the actual settings boundary."""

import threading
from types import SimpleNamespace

import pytest

from moex_spread_lab.core.settings import read_settings
from moex_spread_lab.core.w0 import W0Error
from moex_spread_lab.web.dispatch import handle_post_settings


@pytest.mark.parametrize(
    "params",
    [
        {"entry_z": 0.5, "exit_z": 0.6},
        {"lookback": 6.5},
        {"lookback": 999},
        {"foreign": 1},
    ],
)
def test_invalid_start_constants_do_not_persist_other_settings(tmp_path, params):
    store = SimpleNamespace(
        inputs=SimpleNamespace(root=tmp_path), settings_and_search_history_lock=threading.Lock()
    )
    before = read_settings(tmp_path)
    with pytest.raises(W0Error):
        handle_post_settings(
            "/api/settings",
            {
                "optuna_trials": 3,
                "search_start_parameters": {"mean_reversion": params},
            },
            store,
        )
    assert read_settings(tmp_path) == before
