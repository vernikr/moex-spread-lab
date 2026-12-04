#!/usr/bin/env bash
# Tier-1 repository gate; see scripts/check_health.py (--help) for modes and exit codes.
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# Magic-number registry gate (issue #401, D3/D4): no unapproved numeric literals
# outside packages/core/src/moex_spread_lab/core/constants.py; every registry entry needs a `why:`.
# Prefer the project venv: a bare `python3` on macOS can be the 3.9 system
# interpreter, which cannot parse the gate scripts.
if [ -x "$ROOT/.venv/bin/python" ]; then
  PY=("$ROOT/.venv/bin/python")
elif command -v uv >/dev/null 2>&1; then
  PY=(uv run --no-sync python)
else
  PY=(python3)
fi
"${PY[@]}" "$ROOT/scripts/check_magic_numbers.py" || exit 1

exec "${PY[@]}" "$ROOT/scripts/check_health.py" "$@"
