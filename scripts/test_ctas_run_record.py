#!/usr/bin/env python3
"""Tests of scripts/ctas_run_record.py. Every number here is made up."""
from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ctas_run_record as record


def epoch(clock: str) -> int:
    return int(datetime.fromisoformat(f"2026-12-25T{clock}+00:00").timestamp())


LOG = """2026-12-25 05:10:00 UTC  starting
2026-12-25 05:20:00 UTC  phase  export took 600s
2026-12-25 05:24:00 UTC  phase  link-check took 240s
"""


def git(where: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(where), *args], check=True, capture_output=True, text=True).stdout


class RunRecord(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        (self.dir / "publish").mkdir()
        self.log = self.dir / "publish/publish.log"
        self.log.write_text(LOG)

    def test_meminfo(self):
        text = "MemTotal: 16384000 kB\nMemAvailable: 2048000 kB\nSwapTotal: 4096 kB\nSwapFree: 0 kB\n"
        self.assertEqual(record.used_mib(text), (14000, 4))

    def test_peak_belongs_to_the_step_it_fell_in(self):
        samples = [(epoch("05:12:00"), 9216, 0), (epoch("05:19:59"), 14336, 1024),
                   (epoch("05:22:00"), 2048, 0), (epoch("05:30:00"), 5120, 0)]
        steps = record.step_peaks(str(self.log), samples)
        self.assertEqual([(s["step"], s["peak_gib"], s["samples"]) for s in steps],
                         [("export", 14.0, 2), ("link-check", 2.0, 1), ("after-link-check", 5.0, 1)])

    def test_a_step_with_no_sample_says_so(self):
        steps = record.step_peaks(str(self.log), [])
        self.assertEqual([s["peak_gib"] for s in steps], [None, None])
        self.assertEqual(record.step_peaks(str(self.dir / "absent.log"), []), [])

    def database(self) -> str:
        path = self.dir / "soc.db"
        rows = [{"at": "2026-12-25T04:00:00+00:00", "hour": 3, "status": 403},
                {"at": "2026-12-25T05:05:00+00:00", "hour": 4, "status": 200},
                {"at": "2026-12-25T05:05:05+00:00", "hour": "full", "status": None}]
        db = sqlite3.connect(path)
        db.execute("CREATE TABLE connector_checkpoints (source_id TEXT, metadata_json TEXT)")
        db.execute("INSERT INTO connector_checkpoints VALUES ('tns', ?)", (json.dumps({"requests": rows}),))
        db.commit()
        db.close()
        return str(path)

    def test_only_this_runs_requests(self):
        rows = record.tns_requests(self.database(), epoch("05:00:00"))
        self.assertEqual([(r["file"], r["status"]) for r in rows], [("4", 200), ("full", None)])
        self.assertEqual(record.tns_requests(str(self.dir / "none.db"), 0), [])

    def test_two_runs_and_a_second_push_of_one(self):
        remote, work = self.dir / "remote.git", self.dir / "work"
        subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
        subprocess.run(["git", "clone", "-q", str(remote), str(work)], check=True, capture_output=True)
        git(work, "config", "user.name", "t")
        git(work, "config", "user.email", "t@example.invalid")
        db = self.database()
        samples = self.dir / "mem.tsv"
        samples.write_text(f"{epoch('05:15:00')} 3072 0\n")

        def push(run_id, *extra):
            env = {"GITHUB_RUN_ID": run_id, "RUNNER_NAME": "made-up runner", "GITHUB_RUN_ATTEMPT": "1"}
            with mock.patch.dict("os.environ", env):
                self.assertEqual(record.main(["push", "--repo-dir", str(work), "--db", db,
                                              "--since", str(epoch("05:00:00")), *extra]), 0)
            return json.loads(git(remote, "show", f"run-reports:{record.PATH}"))["runs"]

        push("1")
        push("2")
        runs = push("2", "--samples", str(samples), "--log", str(self.log))
        self.assertEqual([r["run_id"] for r in runs], ["1", "2"])
        self.assertEqual(runs[1]["steps"][0]["peak_gib"], 3.0)
        self.assertEqual(runs[1]["runner"], "made-up runner")
        self.assertEqual(len(runs[0]["tns_requests"]), 2)

    def test_a_run_without_steps_counts_as_a_failure(self):
        # Review C item 3: a run killed during publishing never reaches the exit handler; its
        # record has TNS requests and steps []. Reading the records for "largest peak under the
        # line" must not pass it.
        good = {"run_id": "1", "attempt": "1", "recorded_at": "x", "steps": [{"name": "export", "peak_gib": 12.3}], "tns_requests": []}
        killed = {"run_id": "2", "attempt": "1", "recorded_at": "y", "steps": [], "tns_requests": [{"hour": "h", "status": 200}]}
        heavy = {"run_id": "3", "attempt": "1", "recorded_at": "z", "steps": [{"name": "export", "peak_gib": 15.1}], "tns_requests": []}
        lines, ok = record.read(json.dumps({"runs": [good]}), 14.6)
        self.assertTrue(ok); self.assertIn("peak 12.3", lines[0])
        lines, ok = record.read(json.dumps({"runs": [good, killed]}), 14.6)
        self.assertFalse(ok); self.assertIn("FAILED: no steps", lines[1])
        lines, ok = record.read(json.dumps({"runs": [heavy]}), 14.6)
        self.assertFalse(ok); self.assertIn("over the line", lines[0])
        path = self.dir / "run-record.json"; path.write_text(json.dumps({"runs": [killed]}))
        self.assertEqual(record.main(["read", str(path), "--line-gib", "14.6"]), 1)
        path.write_text(json.dumps({"runs": [good]}))
        self.assertEqual(record.main(["read", str(path), "--line-gib", "14.6"]), 0)

    def test_the_list_is_bounded(self):
        document = ""
        for number in range(record.RUNS_KEPT + 5):
            run = {"run_id": str(number), "attempt": "1", "steps": [], "tns_requests": []}
            document = json.dumps(record.merged(document, run))
        runs = json.loads(document)["runs"]
        self.assertEqual((len(runs), runs[0]["run_id"]), (record.RUNS_KEPT, "5"))

    def test_the_gap_download_is_one_more_request(self):
        path = self.dir / "gap.json"
        path.write_text(json.dumps({"at": "2026-12-25T05:00:00+00:00", "hour": "full", "status": 403}))
        self.assertEqual(record.read_request(str(path))[0]["status"], 403)
        self.assertEqual(record.read_request(str(self.dir / "none.json")), [])


class Wiring(unittest.TestCase):
    """The gap fill is off unless a person chose it, and only a manual start offers the choice."""

    def test_off_by_default(self):
        root = Path(__file__).resolve().parent.parent
        workflow = (root / ".github/workflows/ctas-cloud.yml").read_text()
        runner = (root / "scripts/ctas_cloud_run.sh").read_text()
        self.assertIn("options: [off, count, apply]\n        default: off", workflow)
        self.assertIn("CTAS_GAP_FILL: ${{ inputs.gap_fill || 'off' }}", workflow)
        self.assertIn('case "${CTAS_GAP_FILL:-off}" in\n    off) return 0', runner)
        self.assertNotIn("gap_fill=", runner.split("gh workflow run ctas-cloud.yml")[1].split("\n")[0])


if __name__ == "__main__":
    unittest.main()
