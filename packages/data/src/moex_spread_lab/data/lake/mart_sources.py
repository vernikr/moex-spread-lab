"""Byte-bound source inventory for safe reuse of an already verified mart.

No mtime shortcut: additions, removals and content changes invalidate reuse.
The inventory intentionally over-includes w1 files rather than assuming only
currently required windows can affect the full mart.
"""

from __future__ import annotations

from pathlib import Path

from moex_spread_lab.core.w0 import canonical_bytes, sha256_bytes, sha256_file

HISTORY_FOLDERS = ("spread-history-cache", "carry-history-cache", "carry-screen-history-cache")


def source_fingerprint(root: Path, shared: Path) -> str:
    paths = {
        p.relative_to(root).as_posix(): p
        for p in (root / "data/w1").rglob("*")
        if p.is_file() and "mart" not in p.relative_to(root / "data/w1").parts
    }
    directories: dict[str, bool] = {}
    for folder in HISTORY_FOLDERS:
        generated = root / "data/w1/history" / folder
        directories["generated/" + folder] = generated.is_dir()
        directories["legacy/" + folder] = (
            (shared / "data" / folder).is_dir() if not generated.is_dir() else False
        )
        if not generated.is_dir():
            for p in (shared / "data" / folder).rglob("*"):
                if p.is_file():
                    paths[p.relative_to(shared).as_posix()] = p
    for rel in ("data/benchmark/lqdt-lineage.json", "data/benchmark-cache/CBR_RUONIA.json"):
        paths[rel] = shared / rel
    inventory = {rel: sha256_file(p) if p.is_file() else None for rel, p in sorted(paths.items())}
    return sha256_bytes(
        canonical_bytes(
            {"schema": "mart-sources.v1", "files": inventory, "directories": directories}
        )
    )
