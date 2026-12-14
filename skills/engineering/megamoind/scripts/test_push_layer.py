import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import push_layer  # noqa: E402


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


class PushLayer(unittest.TestCase):
    def setUp(self):
        root = Path(tempfile.mkdtemp())
        self.origin, self.repo = root / "origin.git", root / "repo"
        git(root, "init", "--quiet", "--bare", "-b", "main", str(self.origin))
        git(root, "clone", "--quiet", str(self.origin), str(self.repo))
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "t")
        self.commit("main.txt", "m1")
        git(self.repo, "push", "--quiet", "-u", "origin", "main")
        git(self.repo, "remote", "set-head", "origin", "main")
        git(self.repo, "switch", "--quiet", "-c", "base")
        self.commit("base.txt", "b1")
        git(self.repo, "push", "--quiet", "origin", "base")
        git(self.repo, "switch", "--quiet", "-c", "layer")
        self.commit("layer.txt", "l1")

    def commit(self, name, text):
        (self.repo / name).write_text(text + "\n")
        git(self.repo, "add", name)
        git(self.repo, "commit", "--quiet", "-m", text)

    def rebase_base_locally(self):
        git(self.repo, "switch", "--quiet", "main")
        self.commit("main2.txt", "m2")
        git(self.repo, "push", "--quiet", "origin", "main")
        git(self.repo, "rebase", "--quiet", "main", "base")
        git(self.repo, "rebase", "--quiet", "base", "layer")

    def run_push(self, *layers):
        return push_layer.push_layers(str(self.repo), list(layers), "base")

    def test_a_layer_on_a_base_in_sync_pushes_its_tip(self):
        lines, code = self.run_push("layer")
        self.assertEqual(code, 0)
        self.assertEqual(git(self.repo, "rev-parse", "origin/layer"), git(self.repo, "rev-parse", "layer"))
        self.assertEqual(lines[-1], "open-with: but")

    def test_a_layer_on_a_rebased_base_is_replayed_onto_the_origin_base(self):
        origin_base = git(self.repo, "rev-parse", "origin/base")
        self.rebase_base_locally()
        lines, code = self.run_push("layer")
        self.assertEqual(code, 0)
        self.assertEqual(git(self.repo, "rev-parse", "origin/layer~1"), origin_base)
        self.assertEqual(git(self.repo, "diff", "--name-only", "origin/base", "origin/layer"), "layer.txt")
        self.assertIn("replayed onto origin/base", lines[0])
        self.assertEqual(lines[-1], "open-with: gh")

    def test_a_layer_already_on_origin_is_skipped(self):
        self.run_push("layer")
        lines, _ = self.run_push("layer")
        self.assertTrue(lines[0].startswith("skipped layer"))

    def test_the_upper_layer_follows_the_replayed_lower_one(self):
        git(self.repo, "switch", "--quiet", "-c", "upper")
        self.commit("upper.txt", "u1")
        self.rebase_base_locally()
        git(self.repo, "rebase", "--quiet", "layer", "upper")
        _, code = self.run_push("layer", "upper")
        self.assertEqual(code, 0)
        self.assertEqual(git(self.repo, "rev-parse", "origin/upper~1"), git(self.repo, "rev-parse", "origin/layer"))
        self.assertEqual(git(self.repo, "diff", "--name-only", "origin/layer", "origin/upper"), "upper.txt")

    def test_a_replay_that_conflicts_is_refused_and_nothing_is_pushed(self):
        git(self.repo, "switch", "--quiet", "base")
        self.commit("layer.txt", "from-base")
        git(self.repo, "switch", "--quiet", "layer")
        git(self.repo, "reset", "--quiet", "--hard", "base")
        self.commit("layer.txt", "l1\nl2")
        lines, code = self.run_push("layer")
        self.assertEqual(code, 1)
        self.assertTrue(lines[0].startswith("refused layer"))
        self.assertEqual(git(self.repo, "ls-remote", "origin", "refs/heads/layer"), "")


class Behind(unittest.TestCase):
    def setUp(self):
        case = PushLayer()
        case.setUp()
        self.repo, self.commit = case.repo, case.commit
        git(self.repo, "switch", "--quiet", "-c", "ticket", "main")
        self.commit("ticket.txt", "t1")
        git(self.repo, "switch", "--quiet", "main")
        self.commit("main3.txt", "m3")
        git(self.repo, "push", "--quiet", "origin", "main")

    def test_a_layer_behind_the_default_branch_is_not_pushed(self):
        lines, code = push_layer.push_layers(str(self.repo), ["ticket"], "main")
        self.assertEqual((code, lines), (3, ["behind: 1 commits of origin/main"]))
        self.assertEqual(git(self.repo, "ls-remote", "origin", "refs/heads/ticket"), "")

    def test_behind_ok_pushes_anyway(self):
        _, code = push_layer.push_layers(str(self.repo), ["ticket"], "main", behind_ok=True)
        self.assertEqual(code, 0)
        self.assertNotEqual(git(self.repo, "ls-remote", "origin", "refs/heads/ticket"), "")


if __name__ == "__main__":
    unittest.main()
