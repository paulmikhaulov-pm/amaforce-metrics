"""Frozen seed export used by the tests: data/transitions.csv as uploaded on 2026-11-30.

Tests run against this fixed file, not against live data, so they check
definitions only. Locally set SEED_CSV to a copy of the export to skip git.
"""
import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path

SEED_COMMIT = "31e65421bd2c29a4a644b36f6e673a505669dcda"
ROOT = Path(__file__).resolve().parent.parent
MONTHS_PINNED = 4            # July-October 2026: closed history


def seed_csv():
    if os.environ.get("SEED_CSV"):
        return os.environ["SEED_CSV"]
    out = Path(tempfile.gettempdir()) / f"seed-{SEED_COMMIT[:8]}.csv"
    if out.exists():
        return str(out)
    git = ["git", "-C", str(ROOT)]
    if subprocess.run(git + ["cat-file", "-e", SEED_COMMIT], capture_output=True).returncode != 0:
        subprocess.run(git + ["fetch", "--quiet", "--depth=1", "origin", SEED_COMMIT], check=True)
    blob = subprocess.run(git + ["show", f"{SEED_COMMIT}:data/transitions.csv"],
                          check=True, capture_output=True).stdout
    out.write_bytes(blob)
    return str(out)


def pinned_view(data):
    """Drop run-dependent fields and keep only closed months of every per-month series."""
    n = len(data["months"])

    def cut(x):
        if isinstance(x, dict):
            return {k: cut(v) for k, v in x.items()}
        if isinstance(x, list) and len(x) == n and not any(isinstance(v, (dict, list)) for v in x):
            return [cut(v) for v in x[:MONTHS_PINNED]]
        if isinstance(x, list):
            return [cut(v) for v in x]
        return x

    view = cut({k: v for k, v in data.items() if k not in ("generatedAt",)})
    # Values from the live task list and capacity file are not part of the frozen seed.
    for k in ("arrived", "overdue", "bugsOpened", "bugsClosed", "arrivedPerDay", "backlogGrowth", "capacity"):
        view["team"].pop(k, None)
    return view


def fingerprints(view):
    """sha256 per metric group: small, exact, and diff-friendly enough to see what moved."""
    out = {}
    for k, v in view.items():
        groups = v.items() if k in ("team", "people") else [(None, v)]
        for sub, val in groups:
            key = f"{k}.{sub}" if sub else k
            out[key] = hashlib.sha256(json.dumps(val, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]
    return out
