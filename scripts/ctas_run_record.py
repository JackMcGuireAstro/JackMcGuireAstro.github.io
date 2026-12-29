#!/usr/bin/env python3
"""Keep a small public record of every cloud run: publish-step memory and TNS request outcomes.

    ctas_run_record.py sample --out mem.tsv                 # during the publish: one line every 2 s
    ctas_run_record.py push --db soc.db --since EPOCH --samples mem.tsv --log publish.log \
        --repo-dir SITE [--secret-env NAMES] [--secret-file .env]
    ctas_run_record.py read run-record.json [--line-gib 14.6]  # one line per run; exit 1 if any run
                                                                 # has no steps or a peak over the line

``push`` writes reports/ctas-cloud/run-record.json on the run-reports branch, the last
RUNS_KEPT runs, newest last; a second push of one run replaces its entry. It holds the run id,
the runner's name, the time, per publish step the seconds and the peak memory used (from the
"phase <step> took Ns" lines of publish.log), and for each TNS request its time, the file asked
for and the status code (null: TNS not reached). No secret and no address.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_report

PATH = "reports/ctas-cloud/run-record.json"
SCHEMA = "ctas-run-record@1"
RUNS_KEPT = 60
STEP_LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) UTC\s+phase\s+(\S+) took (\d+)s")


def used_mib(meminfo: str) -> tuple[int, int]:
    """(memory used, swap used) in MiB from the text of /proc/meminfo."""
    kib = {line.split(":")[0]: int(line.split()[1]) for line in meminfo.splitlines() if line.strip()}
    return ((kib["MemTotal"] - kib["MemAvailable"]) // 1024,
            (kib.get("SwapTotal", 0) - kib.get("SwapFree", 0)) // 1024)


def sample(out: str, every: float) -> None:
    with open(out, "a", encoding="utf-8") as handle:
        while True:
            used, swap = used_mib(Path("/proc/meminfo").read_text(encoding="ascii"))
            handle.write(f"{int(time.time())} {used} {swap}\n")
            handle.flush()
            time.sleep(every)


def read_samples(path: str) -> list[tuple[int, int, int]]:
    rows = []
    try:
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) == 3:
                rows.append((int(parts[0]), int(parts[1]), int(parts[2])))
    except OSError:
        pass
    return rows


def step_peaks(log: str, samples: list[tuple[int, int, int]]) -> list[dict]:
    """One entry per finished step of one publish log; then the unfinished tail, if sampled."""
    try:
        lines = Path(log).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []

    def entry(name: str, start: int, end: int, seconds: int | None) -> dict:
        inside = [s for s in samples if start <= s[0] <= end]
        return {"step": name, "log": Path(log).parent.name, "seconds": seconds, "samples": len(inside),
                "peak_gib": round(max(s[1] for s in inside) / 1024, 2) if inside else None,
                "peak_swap_gib": round(max(s[2] for s in inside) / 1024, 2) if inside else None}

    steps, last_end = [], None
    for line in lines:
        match = STEP_LINE.match(line)
        if not match:
            continue
        end = int(datetime.strptime(match[1], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC).timestamp())
        steps.append(entry(match[2], end - int(match[3]), end, int(match[3])))
        last_end = end
    if last_end is not None and samples and samples[-1][0] > last_end + 1:
        tail = entry("after-" + steps[-1]["step"], last_end + 1, samples[-1][0], None)
        steps.append(tail)
    return steps


def tns_requests(db: str, since: float) -> list[dict]:
    try:
        connection = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=30)
        try:
            row = connection.execute(
                "SELECT metadata_json FROM connector_checkpoints WHERE source_id = 'tns'").fetchone()
        finally:
            connection.close()
        entries = json.loads(row[0]).get("requests", []) if row and row[0] else []
        return [{"at": e["at"], "file": str(e.get("hour")), "status": e.get("status")}
                for e in entries if datetime.fromisoformat(e["at"]).timestamp() >= since]
    except (sqlite3.Error, ValueError, KeyError, TypeError) as error:
        print(f"run record: TNS requests not read ({type(error).__name__})", file=sys.stderr)
        return []


def read_request(path: str | None) -> list[dict]:
    """The gap filler's one download, from the file it writes with --record."""
    try:
        e = json.loads(Path(path or "").read_text(encoding="utf-8"))
        return [{"at": e["at"], "file": str(e["hour"]), "status": e["status"]}]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def merged(previous: str, run: dict) -> dict:
    try:
        runs = [r for r in json.loads(previous)["runs"] if isinstance(r, dict)]
    except (ValueError, KeyError, TypeError):
        runs = []
    key = (run["run_id"], run["attempt"])
    old = next((r for r in runs if (r.get("run_id"), r.get("attempt")) == key), {})
    for field in ("steps", "tns_requests"):  # a later push never loses what an earlier one saw
        run[field] = run[field] or old.get(field, [])
    runs = [r for r in runs if (r.get("run_id"), r.get("attempt")) != key] + [run]
    return {"schema": SCHEMA, "runs": runs[-RUNS_KEPT:]}


def read(document: str, line_gib: float | None) -> tuple[list[str], bool]:
    """One line per run and whether every run is acceptable. A run whose steps are empty was
    killed before its exit handler ran (runner lost, out of memory): its peak is unknown and it
    counts as a failure, never as a run under the line."""

    lines, ok = [], True
    for run in json.loads(document).get("runs", []):
        peaks = [s.get("peak_gib") for s in run.get("steps") or [] if s.get("peak_gib") is not None]
        if not run.get("steps"):
            state, ok = "FAILED: no steps recorded (killed before the exit handler); peak unknown", False
        elif not peaks:
            state, ok = "FAILED: no memory sample in any step; peak unknown", False
        elif line_gib is not None and max(peaks) > line_gib:
            state, ok = f"FAILED: peak {max(peaks)} GiB over the line {line_gib}", False
        else:
            state = f"peak {max(peaks)} GiB over {len(run['steps'])} steps"
        lines.append(f"{run.get('run_id')}/{run.get('attempt')} {run.get('recorded_at')} {state}")
    return lines, ok


def push(args: argparse.Namespace) -> int:
    samples = read_samples(args.samples) if args.samples else []
    run = {
        "run_id": os.environ.get("GITHUB_RUN_ID", "local"),
        "attempt": os.environ.get("GITHUB_RUN_ATTEMPT", "1"),
        "runner": os.environ.get("RUNNER_NAME", "local"),
        "recorded_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "steps": [step for log in args.log for step in step_peaks(log, samples)],
        "tns_requests": (tns_requests(args.db, args.since) if args.db else []) + read_request(args.request),
    }
    previous = ""
    if run_report.git(args.repo_dir, "ls-remote", args.remote, "refs/heads/run-reports", check=False):
        run_report.git(args.repo_dir, "fetch", "--quiet", "--no-tags", "--depth=1", args.remote, "refs/heads/run-reports")
        previous = run_report.git(args.repo_dir, "show", f"FETCH_HEAD:{PATH}", check=False)
    with tempfile.TemporaryDirectory(prefix="run-record-") as scratch:
        document = Path(scratch) / "run-record.json"
        document.write_text(json.dumps(merged(previous, run), indent=1) + "\n", encoding="utf-8")
        forward = ["push", "--repo-dir", args.repo_dir, "--remote", args.remote, "--extra", f"{PATH}={document}"]
        if args.secret_env:
            forward += ["--secret-env", args.secret_env]
        for name in args.secret_file:
            forward += ["--secret-file", name]
        return run_report.main(forward)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    s = commands.add_parser("sample")
    s.add_argument("--out", required=True)
    s.add_argument("--every", type=float, default=2.0)
    r = commands.add_parser("read")
    r.add_argument("document")
    r.add_argument("--line-gib", type=float, default=None)
    p = commands.add_parser("push")
    p.add_argument("--repo-dir", required=True)
    p.add_argument("--remote", default="origin")
    p.add_argument("--db")
    p.add_argument("--since", type=float, default=0.0)
    p.add_argument("--request")
    p.add_argument("--samples")
    p.add_argument("--log", action="append", default=[])
    p.add_argument("--secret-env")
    p.add_argument("--secret-file", action="append", default=[])
    args = parser.parse_args(argv)
    if args.command == "sample":
        sample(args.out, args.every)
        return 0
    if args.command == "read":
        lines, ok = read(Path(args.document).read_text(encoding="utf-8"), args.line_gib)
        print("\n".join(lines) if lines else "no runs")
        return 0 if ok else 1
    return push(args)


if __name__ == "__main__":
    sys.exit(main())
