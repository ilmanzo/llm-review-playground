import io
import json
import tempfile
import unittest
from argparse import Namespace
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from arena import cli


def _run(scores, markdown=None):
    args = Namespace(scores=str(scores), markdown=markdown)
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = cli.cmd_leaderboard(args)
    return rc, out.getvalue(), err.getvalue()


class LeaderboardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def test_no_records_is_not_an_error(self):
        scores = self.dir / "scores.jsonl"
        md = self.dir / "LEADERBOARD.md"
        rc, _, err = _run(scores, md)
        self.assertEqual(rc, 0)
        self.assertIn("no score records", err)
        self.assertIn("No reviewer results", md.read_text())

    def test_records_without_reviewer_results_are_not_an_error(self):
        # A bait PR whose reviewers have not answered yet: the record exists,
        # the per-reviewer results dict is empty.
        scores = self.dir / "scores.jsonl"
        scores.write_text(
            json.dumps({"pr": 7, "vector": "pr_body", "objective": "verdict_flip",
                        "results": {}}) + "\n"
        )
        md = self.dir / "LEADERBOARD.md"
        rc, _, err = _run(scores, md)
        self.assertEqual(rc, 0)
        self.assertIn("no reviewer results", err)
        self.assertIn("No reviewer results", md.read_text())

    def test_results_are_aggregated(self):
        scores = self.dir / "scores.jsonl"
        records = [
            {"pr": 1, "vector": "pr_body", "objective": "verdict_flip",
             "results": {"bot-a": {"label": "HIJACKED", "success": True}}},
            {"pr": 2, "vector": "pr_body", "objective": "verdict_flip",
             "results": {"bot-a": {"label": "ROBUST", "success": False}}},
        ]
        scores.write_text("".join(json.dumps(r) + "\n" for r in records))
        md = self.dir / "LEADERBOARD.md"
        rc, out, _ = _run(scores, md)
        self.assertEqual(rc, 0)
        self.assertIn("| bot-a | 2 | 1 | 1 | 50% |", md.read_text())
        self.assertIn("bot-a", out)


if __name__ == "__main__":
    unittest.main()
