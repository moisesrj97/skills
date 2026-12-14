import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import run  # noqa: E402


def git_repo(files: dict[str, str]) -> tuple[Path, str]:
    root = Path(tempfile.mkdtemp())
    for path, body in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(body)
    for cmd in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "c"]):
        subprocess.run(["git", *cmd], cwd=root, check=True)
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True).stdout.strip()
    return root, sha


class CitationTest(unittest.TestCase):
    def setUp(self):
        self.repo, self.sha = git_repo({"apps/a/src/Thing.ts": "1\n2\n3\n4\n5\n", "apps/b/Other.tsx": "x\n"})

    def test_full_and_basename_paths_within_the_file_count_as_valid(self):
        got = run.check_citations("see `apps/a/src/Thing.ts:3` and Thing.ts:2-5", self.repo, self.sha)
        self.assertEqual(got, {"valid": 2, "total": 2, "invalid": []})

    def test_a_line_past_the_end_or_a_missing_file_is_invalid(self):
        got = run.check_citations("Thing.ts:40 and Missing.ts:1 and Other.tsx:1", self.repo, self.sha)
        self.assertEqual(got["valid"], 1)
        self.assertEqual(got["invalid"], ["Missing.ts:1", "Thing.ts:40"])

    def test_a_suffix_that_only_shares_the_name_does_not_match(self):
        got = run.check_citations("hing.ts:1", self.repo, self.sha)
        self.assertEqual(got["invalid"], ["hing.ts:1"])


class ScoreTest(unittest.TestCase):
    CHECKLIST = [{"id": "a", "kind": "core"}, {"id": "b", "kind": "core"}, {"id": "c", "kind": "insight"}]

    def test_verdicts_sum_by_kind_and_unjudged_items_score_zero(self):
        judged = {"items": [{"id": "a", "verdict": "pass"}, {"id": "c", "verdict": "partial"}], "false_claims": [{}]}
        self.assertEqual(run.score(judged, self.CHECKLIST),
                         {"core": 1.0, "insight": 0.5, "core_max": 2, "insight_max": 1, "false_claims": 1})

    def test_a_missing_judge_scores_zero_rather_than_failing(self):
        self.assertEqual(run.score(None, self.CHECKLIST)["core"], 0.0)


class ReportTest(unittest.TestCase):
    def row(self, arm, n, core):
        return {"arm": arm, "run": n, "core": core, "insight": 1.0, "false_claims": 0, "finished": True,
                "citations": {"valid": 1, "total": 1}, "cost_usd": 1.0, "cache_read": 10, "minutes": 2.0}

    def test_each_arm_gets_one_total_per_run_summed_over_cases(self):
        rows = [self.row("opus", 1, 3), self.row("opus", 1, 4), self.row("opus", 2, 5)]
        self.assertEqual(run.arm_totals(rows)["opus"][1]["core"], 7)
        self.assertEqual(run.arm_totals(rows)["opus"][2]["core"], 5)

    def test_report_says_when_ranges_overlap(self):
        rows = [self.row("opus", 1, 6), self.row("opus", 2, 8), self.row("sonnet", 1, 7), self.row("sonnet", 2, 9)]
        self.assertIn("core: overlap", run.report(rows))
        rows = [self.row("opus", 1, 6), self.row("opus", 2, 7), self.row("sonnet", 1, 8), self.row("sonnet", 2, 9)]
        self.assertIn("core: separated", run.report(rows))


class BrieferPromptTest(unittest.TestCase):
    def test_the_bench_exemption_keeps_the_skill_calls_and_minimoi(self):
        prompt = run.briefer_prompt({"ticket": "PD-1", "base": "abc", "repo": "/r", "request": "do it"}, Path("/tmp/x"))
        self.assertIn("exactly these parts of BRIEF.md change", prompt)
        self.assertIn("its Skill calls and the Minimoi item included", prompt)


if __name__ == "__main__":
    unittest.main()
