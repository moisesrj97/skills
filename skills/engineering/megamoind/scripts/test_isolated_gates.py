import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import isolated_gates  # noqa: E402
from test_preflight import git  # noqa: E402


def package(root, path, name, deps=(), scripts=None):
    (root / path).mkdir(parents=True, exist_ok=True)
    (root / path / "package.json").write_text(json.dumps(
        {"name": name, "dependencies": {d: "workspace:*" for d in deps}, "scripts": scripts or {}}))


class BuildOrder(unittest.TestCase):
    def test_builds_the_touched_packages_dependencies_transitively_dependencies_first(self):
        root = Path(tempfile.mkdtemp())
        package(root, "packages/contracts", "@x/contracts")
        package(root, "packages/commons", "@x/commons", deps=["@x/contracts"])
        package(root, "packages/unused", "@x/unused")
        package(root, "apps/web", "@x/web", deps=["@x/commons", "react"])
        package(root, "apps/web/node_modules/@x/stale", "@x/stale")
        packages = isolated_gates.preflight.workspace_packages(root)
        self.assertNotIn("@x/stale", packages)
        self.assertEqual(isolated_gates.build_order(packages, [root / "apps/web"]), ["@x/contracts", "@x/commons"])


class Repo:
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        root = self.root
        (root / ".gitignore").write_text(".env*\nnode_modules\nbuild\n")
        package(root, ".", "monorepo")
        package(root, "packages/lib", "@x/lib", scripts={"build": "mkdir -p build && cp src.txt build/out.txt"})
        (root / "packages/lib/src.txt").write_text("base")
        package(root, "apps/web", "@x/web", deps=["@x/lib"])
        (root / "apps/web/index.txt").write_text("base")
        git(root, "init", "-q", "-b", "main")
        git(root, "add", "-A")
        git(root, "commit", "-qm", "base")
        git(root, "switch", "-qc", "feature")
        (root / "apps/web/index.txt").write_text("feature")
        git(root, "commit", "-qam", "feature")
        (root / "packages/lib/src.txt").write_text("another branch's change")
        (root / ".env.test").write_text("KEY=1")

    def run_gates(self, *gates, branch="feature", arms=()):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = isolated_gates.main([branch, "--base", "main", "--repo", str(self.root),
                                        *[a for g in gates for a in ("--gate", g)],
                                        *[a for arm in arms for a in ("--arm", arm)]])
        return code, out.getvalue()

    def worktree_count(self):
        out = subprocess.run(["git", "-C", str(self.root), "worktree", "list"], capture_output=True, text=True).stdout
        return len(out.splitlines())


class EndToEnd(Repo, unittest.TestCase):
    def test_gates_see_the_branch_alone_with_dependencies_built_from_the_copy_and_env_files(self):
        code, out = self.run_gates("grep -qx feature apps/web/index.txt",
                                   "grep -qx base packages/lib/build/out.txt",
                                   "test -f .env.test")
        self.assertEqual((code, out.count("PASS")), (0, 3), out)
        self.assertEqual(self.worktree_count(), 1)

    def test_a_bench_arm_on_the_base_keeps_only_the_results_its_gates_copy_out(self):
        results = Path(tempfile.mkdtemp())
        code, out = self.run_gates(f"cp apps/web/index.txt {results}/main-1",
                                   f"cp apps/web/index.txt {results}/main-2", branch="main")
        self.assertEqual(code, 0, out)
        self.assertEqual([(results / f"main-{n}").read_text() for n in (1, 2)], ["base", "base"])
        self.assertEqual(self.worktree_count(), 1)

    def test_cleanup_removes_exactly_the_kept_worktrees(self):
        parent = Path(tempfile.mkdtemp())
        other = Path(tempfile.mkdtemp(prefix="gates-feature-")) / "repo"
        git(self.root, "worktree", "add", "-q", "--detach", str(other), "main")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            isolated_gates.main(["feature", "--base", "main", "--repo", str(self.root), "--dir", str(parent),
                                 "--keep", "--gate", "true"])
            self.assertEqual(self.worktree_count(), 3)
            isolated_gates.main(["--cleanup", str(parent)])
        self.assertEqual(self.worktree_count(), 2)
        self.assertTrue(other.exists())
        self.assertEqual(list(parent.iterdir()), [])

    def test_keep_without_dir_is_refused(self):
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            isolated_gates.main(["feature", "--repo", str(self.root), "--keep", "--gate", "true"])

    def test_arms_run_in_one_worktree_each_checked_out_at_its_ref(self):
        results = Path(tempfile.mkdtemp())
        code, out = self.run_gates(f"cp apps/web/index.txt {results}/$ARM && git worktree list | wc -l > {results}/$ARM.n",
                                   branch="feature", arms=["main"])
        self.assertEqual(code, 0, out)
        self.assertEqual([(results / a).read_text() for a in ("feature", "main")], ["feature", "base"])
        self.assertEqual((results / "main.n").read_text().strip(), "2")
        self.assertIn("PASS (0): [main]", out)
        self.assertEqual(self.worktree_count(), 1)

    def test_a_failing_gate_exits_1_and_names_its_code(self):
        code, out = self.run_gates("true", "exit 3")
        self.assertEqual(code, 1)
        self.assertIn("FAIL (3): exit 3", out)


class YarnBerryCache(Repo, unittest.TestCase):
    def setUp(self):
        super().setUp()
        (self.root / ".yarnrc.yml").write_text("enableGlobalCache: false\n")
        (self.root / "yarn.lock").write_text("")
        git(self.root, "add", ".yarnrc.yml", "yarn.lock")
        git(self.root, "commit", "-qm", "yarn")
        bin_dir = Path(tempfile.mkdtemp())
        (bin_dir / "yarn").write_text(
            '#!/bin/sh\n'
            'if [ "$1" = config ]; then echo "$PWD/.yarn/cache"; exit 0; fi\n'
            'printf "%s\\n" "$YARN_CACHE_FOLDER" > used-cache.txt\n')
        (bin_dir / "yarn").chmod(0o755)
        self.path = os.environ["PATH"]
        os.environ["PATH"] = f"{bin_dir}:{self.path}"

    def tearDown(self):
        os.environ["PATH"] = self.path

    def test_installs_from_the_shared_checkouts_cache_since_the_copys_is_empty(self):
        cache = self.root.resolve() / ".yarn/cache"
        code, out = self.run_gates(f"grep -qx '{cache}' used-cache.txt")
        self.assertEqual(code, 0, out)


class YarnBerryCacheMiss(YarnBerryCache):
    def setUp(self):
        super().setUp()
        yarn = Path(os.environ["PATH"].split(":")[0]) / "yarn"
        yarn.write_text(
            '#!/bin/sh\n'
            'if [ "$1" = config ]; then echo "$PWD/.yarn/cache"; exit 0; fi\n'
            'if [ "$YARN_ENABLE_NETWORK" = 0 ]; then echo "YN0080: Request blocked"; exit 1; fi\n'
            'printf "%s\\n" "$YARN_CACHE_FOLDER" > used-cache.txt\n')

    def test_a_cache_miss_installs_online_into_the_shared_cache(self):
        cache = self.root.resolve() / ".yarn/cache"
        code, out = self.run_gates(f"grep -qx '{cache}' used-cache.txt")
        self.assertEqual(code, 0, out)


if __name__ == "__main__":
    unittest.main()
