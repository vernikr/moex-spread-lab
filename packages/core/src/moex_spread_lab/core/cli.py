"""CLI commands owned by the core package."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .w0 import W0Error, scan_secrets_detailed


def register(subparsers: Any) -> None:
    scan_parser = subparsers.add_parser(
        "secret-scan", help="scan repository files for credential patterns"
    )
    scan_parser.add_argument("--root", type=Path, default=Path.cwd())
    scan_parser.add_argument("--tracked-only", action="store_true")
    scan_parser.set_defaults(_msl_cli_handler=run)


def run(args: Any) -> int:
    if args.command == "secret-scan":
        try:
            report = scan_secrets_detailed(args.root.resolve(), tracked_only=args.tracked_only)
        except W0Error as exc:
            print(json.dumps({"status": "error", "detail": str(exc)}, sort_keys=True))
            return 2
        findings = report["findings"]
        skipped = report["skipped"]
        status = "failed" if findings else "incomplete" if skipped else "passed"
        print(
            json.dumps(
                {
                    "status": status,
                    "findings": findings,
                    "skipped": skipped,
                },
                sort_keys=True,
            )
        )
        # Findings are policy failures (1); a scan that could not inspect every
        # selected file is an operational failure (2), never a clean result.
        return 1 if findings else 2 if skipped else 0
    return 2
