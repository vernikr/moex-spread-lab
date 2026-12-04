import builtins
import frozendict

builtins.frozendict = frozendict.frozendict

import sys

for p in (
    "packages/core/src",
    "packages/data/src",
    "packages/accounting/src",
    "packages/strategies/src",
    "packages/proof/src",
    "packages/web/src",
    "packages/remote/src",
    "src",
    ".",
):
    sys.path.insert(0, p)

from moex_spread_lab.core._fastcore_loader import load_fastcore

load_fastcore()


def main() -> int:
    import pytest

    return pytest.main(sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())
