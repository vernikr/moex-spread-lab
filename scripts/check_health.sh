#!/usr/bin/env bash
# Tier-1 repository gate; see scripts/check_health.py (--help) for modes and exit codes.
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# Magic-number registry gate (issue #401, D3/D4): no unapproved numeric literals
# outside packages/core/src/moex_spread_lab/core/constants.py; every registry entry needs a `why:`.
python3 "$ROOT/scripts/check_magic_numbers.py" || exit 1

if [ -x "$ROOT/.venv/bin/python" ]; then exec "$ROOT/.venv/bin/python" "$ROOT/scripts/check_health.py" "$@"; fi
exec uv run --no-sync python "$ROOT/scripts/check_health.py" "$@"
