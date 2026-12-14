#!/usr/bin/env python3
"""Push a ticket's layers, bottom first, without republishing a base that `but pull` rebased locally.

Usage: push_layer.py <layer>... --base <base> [--behind-ok] [--repo <dir>]

For each layer, the branch below it is the previous layer, or <base> for the first. When that branch's
local tip differs from origin's (a `but pull` rebased it) and it isn't the default branch, the layer's own
commits are replayed onto origin/<below> and that SHA is pushed; otherwise the layer's tip is. A replay
whose per-file line counts differ from the local layer's is refused. A layer already on origin is skipped.

Prints one line per layer: `<action> <layer> <sha> <how>`. The last line is `open-with: but` when nothing
was replayed, else `open-with: gh` (open those PRs with `gh pr create --base <below> --head <layer>`, since
`but pr new` would force-push the rebased base).
When <base> is the default branch and origin's has commits the bottom layer lacks, nothing is pushed: it
prints `behind: <n> commits of origin/<default>` and exits 3, since CI builds the layer as is, without them.
--behind-ok pushes anyway.
Exit 0: done. 1: a replay conflicted or changed the layer's diff (`refused` line); nothing from that layer up
is pushed. 2: git failed.
"""
import argparse
import re
import subprocess
import sys


class GitError(Exception):
    pass


def git(repo, *args, check=True):
    result = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
    if check and result.returncode != 0:
        raise GitError(f"git {' '.join(args)} exited {result.returncode}: {result.stderr.strip()}")
    return result.stdout.strip() if result.returncode == 0 else None


def rev(repo, ref):
    return git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", check=False)


def default_branch(repo):
    ref = git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD", check=False)
    return ref.removeprefix("origin/") if ref else None


def replay(repo, below, layer):
    out = git(repo, "replay", "--onto", f"origin/{below}", f"{below}..{layer}", check=False)
    if out is None:
        return None
    # Each line is `update <ref> <new> <old>`: the new SHA is the second-to-last field, not the last.
    match = re.search(rf"^update refs/heads/{re.escape(layer)} (\S+) \S+$", out, re.M)
    if not match:
        raise GitError(f"git replay printed no update for {layer}: {out!r}")
    return match.group(1)


def numstat(repo, a, b):
    return git(repo, "diff", "--numstat", a, b)


def push_layers(repo, layers, base, behind_ok=False):
    git(repo, "fetch", "--quiet", "origin")
    default = default_branch(repo)
    if base == default and not behind_ok:
        behind = int(git(repo, "rev-list", "--count", f"{layers[0]}..origin/{default}"))
        if behind:
            return [f"behind: {behind} commits of origin/{default}"], 3
    lines, replayed = [], False
    below = base
    for layer in layers:
        remote_below = rev(repo, f"origin/{below}")
        rebased = below != default and remote_below is not None and rev(repo, below) != remote_below
        if rebased:
            sha = replay(repo, below, layer)
            if sha is None:
                lines.append(f"refused {layer} - replay onto origin/{below} conflicts")
                return lines, 1
            if numstat(repo, below, layer) != numstat(repo, remote_below, sha):
                lines.append(f"refused {layer} {sha} replay onto origin/{below} changes the layer's diff")
                return lines, 1
            how = f"replayed onto origin/{below}"
            replayed = True
        else:
            sha = rev(repo, layer)
            how = "tip"
        remote = rev(repo, f"origin/{layer}")
        if remote == sha:
            lines.append(f"skipped {layer} {sha} already on origin")
        else:
            lease = f"--force-with-lease=refs/heads/{layer}:{remote or ''}"
            git(repo, "push", "--quiet", lease, "origin", f"{sha}:refs/heads/{layer}")
            lines.append(f"pushed {layer} {sha} {how}")
        below = layer
    lines.append(f"open-with: {'gh' if replayed else 'but'}")
    return lines, 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("layers", nargs="+", help="the ticket's layers, bottom first")
    parser.add_argument("--base", required=True)
    parser.add_argument("--behind-ok", action="store_true")
    parser.add_argument("--repo", default=".")
    args = parser.parse_args(argv)
    try:
        repo = git(args.repo, "rev-parse", "--show-toplevel")
        lines, code = push_layers(repo, args.layers, args.base, args.behind_ok)
    except GitError as error:
        print(error, file=sys.stderr)
        return 2
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())
