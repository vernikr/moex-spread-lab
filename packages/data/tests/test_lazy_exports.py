"""The data package root must stay importable without the parquet backend."""

from __future__ import annotations

import subprocess
import sys

import pytest


def test_package_root_imports_no_pyarrow():
    probe = "import sys, moex_spread_lab.data; print('pyarrow' in sys.modules)"
    done = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=True)
    assert done.stdout.strip() == "False"


def test_lake_and_retention_exports_still_resolve():
    import moex_spread_lab.data as data

    assert data.MarketDataStore.__name__ == "MarketDataStore"
    assert data.ParquetBarStore.__name__ == "ParquetBarStore"
    assert data.build_data_inventory.__name__ == "build_data_inventory"
    assert data.build_lineage.__name__ == "build_lineage"


def test_unknown_attribute_raises():
    import moex_spread_lab.data as data

    with pytest.raises(AttributeError):
        _ = data.no_such_export
