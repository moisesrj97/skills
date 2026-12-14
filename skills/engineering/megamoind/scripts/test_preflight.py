import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import preflight  # noqa: E402


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.test", *args],
                   check=True, capture_output=True)


class TouchedPackages(unittest.TestCase):
    def test_maps_changed_files_to_their_nearest_package_and_its_gate_scripts(self):
        root = Path(tempfile.mkdtemp())
        (root / "package.json").write_text(json.dumps({"scripts": {"ci": "turbo ci", "dev": "vite"}}))
        (root / "yarn.lock").write_text("")
        for pkg in ("apps/web", "packages/ui"):
            (root / pkg / "src").mkdir(parents=True)
            (root / pkg / "package.json").write_text(json.dumps(
                {"scripts": {"ci:lint": "biome", "check-types": "tsc", "test-unit": "vitest", "start": "node ."}}))
            (root / pkg / "src/a.ts").write_text("1")
        (root / "lang").mkdir()
        (root / "lang/package.json").write_text(json.dumps({"scripts": {"test": "node --test"}}))
        git(root, "init", "-q", "-b", "main")
        git(root, "add", "-A")
        git(root, "commit", "-qm", "base")
        git(root, "switch", "-qc", "feature")
        (root / "apps/web/src/a.ts").write_text("2")
        git(root, "commit", "-qam", "change")

        (root / "lang/café.ts").write_text("1")
        git(root, "add", "-A")
        git(root, "commit", "-qm", "unicode")
        git(root, "mv", "packages/ui/src/a.ts", "apps/web/src/moved.ts")
        git(root, "commit", "-qm", "move")
        touched = preflight.touched_packages(root, "main", "feature")
        self.assertEqual(touched, {".": {"ci": "turbo ci"},
                                   "apps/web": {"ci:lint": "biome", "check-types": "tsc", "test-unit": "vitest"},
                                   "lang": {"test": "node --test"},
                                   "packages/ui": {"ci:lint": "biome", "check-types": "tsc", "test-unit": "vitest"}})
        self.assertEqual(preflight.package_manager(root), "yarn")


class DependentPackages(unittest.TestCase):
    def test_names_the_workspaces_that_depend_on_a_touched_package(self):
        root = Path(tempfile.mkdtemp())
        for where, name, deps in (("packages/contracts", "@x/contracts", {}),
                                  ("apps/api", "@x/api", {"@x/contracts": "workspace:*"}),
                                  ("apps/editor", "@x/editor", {"@x/api": "workspace:*"}),
                                  ("apps/api/node_modules/@x/stale", "@x/stale", {"@x/contracts": "1"})):
            (root / where).mkdir(parents=True)
            (root / where / "package.json").write_text(json.dumps(
                {"name": name, "devDependencies": deps, "scripts": {"ci:test": "jest", "dev": "vite"}}))
        dependents = preflight.dependent_packages(root, {"packages/contracts": {}})
        self.assertEqual(dependents, {"apps/api": {"ci:test": "jest"}})


class FilesInOtherBranches(unittest.TestCase):
    def test_names_each_other_applied_branch_and_uncommitted_change_touching_a_path(self):
        root = Path(tempfile.mkdtemp())
        for name in ("a.ts", "b.ts", "c.ts"):
            (root / name).write_text("1")
        git(root, "init", "-q", "-b", "main")
        git(root, "add", "-A")
        git(root, "commit", "-qm", "base")
        for branch, file in (("mine", "a.ts"), ("theirs", "a.ts"), ("other", "b.ts")):
            git(root, "switch", "-qc", branch, "main")
            (root / file).write_text(branch)
            git(root, "commit", "-qam", branch)
        base = subprocess.run(["git", "-C", str(root), "rev-parse", "main"], capture_output=True, text=True).stdout.strip()
        status = {"mergeBase": {"commitId": base},
                  "uncommittedChanges": [{"filePath": "c.ts"}],
                  "stacks": [{"assignedChanges": [], "branches": [{"name": "mine"}]},
                             {"assignedChanges": [{"filePath": "b.ts"}], "branches": [{"name": "theirs"}, {"name": "other"}]}]}
        touching = preflight.files_in_other_branches(root, status, ["a.ts", "b.ts", "c.ts", "d.ts"], head="mine")
        self.assertEqual(touching, {"a.ts": ["theirs"], "b.ts": ["other", "(uncommitted)"], "c.ts": ["(uncommitted)"],
                                    "d.ts": []})


class MergedUpstream(unittest.TestCase):
    def test_reads_the_branches_but_status_marks_merged_upstream(self):
        status = """\
╭┄ @ [uncommitted] (no changes)
┊
┊╭┄ at [PD-1-feat] (merged upstream)
┊●   lwpp a
├╯
┊
┊╭┄ eat [PD-2-other]
┊●   uyvp b
├╯
"""
        self.assertEqual(preflight.merged_upstream(status), ["PD-1-feat"])


class IsGate(unittest.TestCase):
    def test_reading_scripts_are_gates_and_writing_ones_are_not(self):
        gates = ["ci", "ci:build", "lint", "test", "test-unit", "e2e", "check-types", "type-check", "typecheck", "tsc",
                 "format:check", "lint:format", "test:db"]
        not_gates = ["deploy:ci", "db:migrate:ci", "release:ci", "publish:ci", "typeorm:migration:run", "format",
                     "lint:fix", "test:watch", "test:update", "dev", "build", "start"]
        self.assertEqual([g for g in gates if not preflight.is_gate(g)], [])
        self.assertEqual([g for g in not_gates if preflight.is_gate(g)], [])


if __name__ == "__main__":
    unittest.main()
