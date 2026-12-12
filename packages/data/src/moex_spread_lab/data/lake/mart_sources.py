"""Byte-bound source inventory for safe reuse of an already verified mart.

Additions, removals and content changes invalidate reuse. The inventory
intentionally over-includes w1 files rather than assuming only currently
required windows can affect the full mart. Every digest is a full content
hash; `FileDigests` only lets one refresh run reuse a hash for a file whose
complete identity (device, inode, size, mtime and ctime) is unchanged (#466).
"""

from __future__ import annotations

import time
from pathlib import Path

from moex_spread_lab.core.constants import DIGEST_RACY_WINDOW_NS
from moex_spread_lab.core.w0 import canonical_bytes, sha256_bytes, sha256_file

from .history_reuse import HISTORY_FOLDERS as HISTORY_FOLDERS

type FileIdentity = tuple[int, int, int, int, int]


def file_identity(path: Path) -> FileIdentity:
    """Stable cache signature: device, inode, size, mtime and ctime."""
    stat = path.stat()
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


class FileDigests:
    """Run-scoped SHA-256 memo keyed by the file's full identity, never by mtime alone.

    The key is `(st_dev, st_ino, st_size, st_mtime_ns, st_ctime_ns)`. Writing,
    replacing, re-linking or `touch`-ing a file changes its inode or ctime
    (which user tools cannot set back), so a changed file is always hashed
    again. A file changed within `DIGEST_RACY_WINDOW_NS` of being hashed is
    never memoized: timestamps tick too coarsely to see a second change. Create
    one per refresh or publication; do not keep it between runs.
    """

    def __init__(self) -> None:
        self._known: dict[FileIdentity, str] = {}

    def sha256(self, path: Path) -> str:
        key = file_identity(path)
        digest = self._known.get(key)
        if digest is None:
            started = time.time_ns()
            digest = sha256_file(path)
            # Racy-clean rule (as in git): a file changed within the timestamp tick
            # could change again without a new stat key, so never memoize it.
            if max(key[3], key[4]) + DIGEST_RACY_WINDOW_NS < started:
                self._known[key] = digest
        return digest


def source_fingerprint(root: Path, shared: Path, digests: FileDigests | None = None) -> str:
    hashes = digests or FileDigests()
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
    inventory = {rel: hashes.sha256(p) if p.is_file() else None for rel, p in sorted(paths.items())}
    return sha256_bytes(
        canonical_bytes(
            {"schema": "mart-sources.v1", "files": inventory, "directories": directories}
        )
    )
