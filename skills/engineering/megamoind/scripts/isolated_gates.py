#!/usr/bin/env python3
"""Run gates on one branch alone, in a throwaway worktree, so other applied branches can't leak in.

Usage: isolated_gates.py <branch> --gate '<cmd>' [--gate '<cmd>']... [--arm <ref>]... [--base <ref>] [--dir <parent>] [--keep]
       isolated_gates.py --cleanup <dir>

Checks <branch> out detached in a new directory (under --dir, default the system temp dir), installs
dependencies offline from the package manager's cache (Yarn Berry's project cache is gitignored, so the
copy reads the shared checkout's; a Yarn Berry install that misses the cache, YN0080, runs again online to
fill it), builds every workspace package the touched
packages depend on (dependencies first, from the copy, so they never resolve to the shared checkout's
builds), copies the shared checkout's untracked .env* files, runs each gate from the copy's root, and
removes the worktree unless --keep. --keep needs --dir and records the worktree in <dir>/gates-worktrees.txt;
--cleanup <dir> removes exactly the worktrees recorded there. Touched packages come from the <base>...<branch> diff (--base
defaults to the default branch).

Each --arm <ref> (a bench's other arms) then runs the same gates in the same worktree, checked out at <ref>
and installed and built again, so a bench pays for one checkout and one cold install. Gates see the ref they
run on as $ARM.

Exit 0: every gate passed. 1: a gate failed (each gate's exit code is printed). 2: setup failed.
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import preflight  # noqa: E402

class SetupError(Exception):
    pass


def sh(cmd, cwd, env=None, shell=False):
    result = subprocess.run(cmd, cwd=cwd, env=env, shell=shell, capture_output=True, text=True)
    if result.returncode != 0:
        shown = cmd if isinstance(cmd, str) else " ".join(cmd)
        raise SetupError(f"{shown} exited {result.returncode}\n{result.stdout[-2000:]}{result.stderr[-2000:]}")
    return result.stdout


def install_command(root, source):
    pm = preflight.package_manager(root)
    if pm == "yarn":
        if (root / ".yarnrc.yml").exists():
            cache = sh(["yarn", "config", "get", "cacheFolder"], source).strip()
            return ["yarn", "install", "--immutable"], {"YARN_ENABLE_NETWORK": "0", "YARN_CACHE_FOLDER": cache}
        return ["yarn", "install", "--offline", "--frozen-lockfile"], {}
    return {
        "pnpm": (["pnpm", "install", "--offline", "--frozen-lockfile"], {}),
        "npm": (["npm", "ci", "--offline"], {}),
        "bun": (["bun", "install", "--frozen-lockfile"], {}),
    }.get(pm, (None, {}))


def build_order(packages, touched_dirs):
    """Workspace dependencies of the touched packages, transitively, dependencies first."""
    def deps(name):
        data = packages[name]["data"]
        names = {**data.get("dependencies", {}), **data.get("devDependencies", {}), **data.get("peerDependencies", {})}
        return sorted(n for n in names if n in packages)

    touched = [n for n, p in packages.items() if p["dir"].resolve() in {d.resolve() for d in touched_dirs}]
    order, visiting, done = [], set(), set()

    def visit(name):
        if name in done or name in visiting:
            return
        visiting.add(name)
        for dep in deps(name):
            visit(dep)
        visiting.discard(name)
        done.add(name)
        order.append(name)

    for name in sorted(touched):
        for dep in deps(name):
            visit(dep)
    return order


def env_files(root):
    out = sh(["git", "ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z"], root)
    return [f for f in filter(None, out.split("\0")) if not f.endswith("/") and Path(f).name.startswith(".env")]


def checkout(root, copy, ref, first):
    if first:
        sh(["git", "worktree", "add", "--detach", str(copy), ref], root)
        for file in env_files(root):
            (copy / file).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root / file, copy / file)
    else:
        sh(["git", "checkout", "--quiet", "--force", "--detach", ref], copy)


def prepare(root, copy, branch, base, first=True):
    checkout(root, copy, branch, first)
    cmd, extra_env = install_command(copy, root)
    if cmd:
        print(f"install: {' '.join(cmd)}", file=sys.stderr)
        try:
            sh(cmd, copy, env={**os.environ, **extra_env})
        except SetupError as error:
            if "YN0080" not in str(error) or "YARN_ENABLE_NETWORK" not in extra_env:
                raise
            print("install: the shared cache misses packages (YN0080), installing online to fill it", file=sys.stderr)
            sh(cmd, copy, env={**os.environ, **extra_env, "YARN_ENABLE_NETWORK": "1"})
    touched = preflight.touched_packages(copy, base, "HEAD") or {}
    pm = preflight.package_manager(copy) or "npm"
    packages = preflight.workspace_packages(copy)
    for name in build_order(packages, [copy / d for d in touched]):
        if "build" in (packages[name]["data"].get("scripts") or {}):
            print(f"build: {name}", file=sys.stderr)
            sh([pm, "run", "build"], packages[name]["dir"])


def run_gates(copy, gates, arm):
    results = []
    for gate in gates:
        print(f"gate: {gate}", file=sys.stderr)
        code = subprocess.run(gate, cwd=copy, shell=True, env={**os.environ, "ARM": arm}).returncode
        results.append((gate, code))
    return results


RECORD = "gates-worktrees.txt"


def cleanup(parent):
    record = Path(parent) / RECORD
    if not record.exists():
        return
    for line in record.read_text().splitlines():
        root, copy = (Path(p) for p in line.split("\t"))
        subprocess.run(["git", "worktree", "remove", "--force", str(copy)], cwd=root, capture_output=True)
        shutil.rmtree(copy.parent, ignore_errors=True)
        print(f"removed: {copy}", file=sys.stderr)
    record.unlink()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("branch", nargs="?")
    parser.add_argument("--gate", action="append", help="one shell command; repeat the flag")
    parser.add_argument("--arm", action="append", default=[], help="another ref to run the gates on; repeat the flag")
    parser.add_argument("--cleanup", metavar="DIR")
    parser.add_argument("--base")
    parser.add_argument("--dir")
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--repo", default=".")
    args = parser.parse_args(argv)
    if args.cleanup:
        cleanup(args.cleanup)
        return 0
    if not args.branch or not args.gate:
        parser.error("a branch and at least one --gate are required")
    if args.keep and not args.dir:
        parser.error("--keep needs --dir, where the kept worktree is recorded for --cleanup")

    root = Path(sh(["git", "rev-parse", "--show-toplevel"], args.repo).strip())
    base = args.base or f"origin/{preflight.default_branch(root)}"
    copy = Path(tempfile.mkdtemp(prefix=f"gates-{args.branch.replace('/', '-')}-", dir=args.dir)) / "repo"
    results = []
    try:
        for i, arm in enumerate([args.branch, *args.arm]):
            prepare(root, copy, arm, base, first=i == 0)
            results += [(f"[{arm}] {gate}" if args.arm else gate, code) for gate, code in run_gates(copy, args.gate, arm)]
    except SetupError as error:
        print(f"setup failed: {error}", file=sys.stderr)
        return 2
    finally:
        if args.keep:
            with (Path(args.dir) / RECORD).open("a") as record:
                record.write(f"{root}\t{copy}\n")
            print(f"kept: {copy}", file=sys.stderr)
        else:
            subprocess.run(["git", "worktree", "remove", "--force", str(copy)], cwd=root, capture_output=True)
            shutil.rmtree(copy.parent, ignore_errors=True)
    for gate, code in results:
        print(f"{'PASS' if code == 0 else 'FAIL'} ({code}): {gate}")
    return 0 if all(code == 0 for _, code in results) else 1


if __name__ == "__main__":
    sys.exit(main())
