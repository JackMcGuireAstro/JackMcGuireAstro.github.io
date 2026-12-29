#!/usr/bin/env python3
"""Warn days before a size limit is reached: exit 1 when a file is at 80% of its limit.

Advisory (check-classes.json: ctas.size-headroom), so it never holds back a release; it
raises the run's WARN line and the check-warning issue. Catalog pages and detail shards
are left out: the exporter packs them up to their limit by design.
"""
from __future__ import annotations

import argparse
import collections
import json
import re
import sys
from pathlib import Path

WARN_AT = 0.80
EXPORTER = Path(__file__).with_name("export_ctas_snapshot.py")


def limit(name: str) -> int:
    """The exporter's own constant, read from its source so the two cannot drift."""
    found = re.search(rf"^{name} = ([0-9 *]+)$", EXPORTER.read_text(), re.M)
    if not found:
        raise SystemExit(f"size limit {name} not found in {EXPORTER.name}")
    value = 1
    for factor in found.group(1).split("*"):
        value *= int(factor)
    return value


def measure(data_dir: Path) -> list[tuple[str, int, int]]:
    files = [path for path in data_dir.rglob("*") if path.is_file()]
    largest = max(files, key=lambda path: path.stat().st_size)
    return [
        ("live-summary.json", (data_dir / "live-summary.json").stat().st_size, limit("LIVE_SUMMARY_MAX_BYTES")),
        (f"largest published file ({largest.name})", largest.stat().st_size, limit("GITHUB_MAX_BLOB_BYTES")),
    ]


def breakdown(data_dir: Path) -> str:
    summary = json.loads((data_dir / "live-summary.json").read_text())
    at = {name: i for i, name in enumerate(summary.get("candidate_columns", []))}
    recent = set(summary.get("recent_reports", {}).get("event_ids", []))
    surveys = collections.Counter(
        str(row[at["discovery_survey"]]) for row in summary.get("candidate_rows", [])
        if "discovery_survey" in at and row[at["event_id"]] in recent)
    return (f"candidate rows {len(summary.get('candidate_rows', []))}; reports in 24 h "
            f"{summary.get('recent_reports', {}).get('count')} (rows carried {len(recent)}: "
            f"{dict(surveys.most_common(4))}); sky rows {len(summary.get('sky', {}).get('rows', []))} "
            f"over {summary.get('sky', {}).get('rows_window_days')} days")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("ctas/data"))
    args = parser.parse_args()
    print(breakdown(args.data_dir))
    near = False
    for label, size, maximum in measure(args.data_dir):
        over = size >= WARN_AT * maximum
        near = near or over
        print(f"{'NEAR LIMIT' if over else 'ok'}: {label} is {size} of {maximum} bytes ({size / maximum:.0%})")
    return 1 if near else 0


if __name__ == "__main__":
    sys.exit(main())
