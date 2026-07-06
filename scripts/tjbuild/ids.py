"""Deterministic Talend internal IDs and workspace id scanning.

Pure leaf module. IDs are stable (seeded by job|version), so regenerating a job
yields identical ids; scan_existing_ids avoids clashing with other workspace jobs.
"""

import contextlib
import hashlib
import re
from pathlib import Path


class IdFactory:
    """Generates stable, unique Talend-style ids ("_" + base64-ish hash)."""

    def __init__(self, seed_prefix, taken=None):
        self.seed_prefix = seed_prefix
        self.taken = set(taken or [])
        self._counter = 0

    def new(self, tag=""):
        while True:
            seed = f"{self.seed_prefix}|{tag}|{self._counter}"
            self._counter += 1
            digest = hashlib.md5(seed.encode("utf-8")).hexdigest()
            candidate = "_" + digest  # 32 hex chars, matching Talend ids
            if candidate not in self.taken:
                self.taken.add(candidate)
                return candidate


def scan_existing_ids(process_dir):
    """Collect ids already used by jobs in the Studio workspace to avoid clashes."""
    ids = set()
    process_dir = Path(process_dir)
    if not process_dir.exists():
        return ids
    pat = re.compile(r'(?:xmi:id|id|property|state|item|process)="(_[^"]+)"')
    for path in process_dir.rglob("*"):
        if path.suffix.lower() in {".item", ".properties"}:
            with contextlib.suppress(OSError):
                ids.update(pat.findall(path.read_text(encoding="utf-8", errors="ignore")))
    return ids
