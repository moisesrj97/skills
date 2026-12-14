#!/usr/bin/env python3
"""Read a base branch's required checks, or wait for a PR's checks to settle.

Usage:
  ci.py required <base>
      Prints the required check names from the branch rulesets and the classic branch
      protection, one per line. Nothing printed means neither declares any; exit 2 when a
      lookup fails.
  ci.py wait (<pr> | --branch <b> [--sha <sha>]) [--required <name>]... [--skip <name>]... [--rerun <name>]... [--interval 30] [--timeout 3600]
      Polls the PR's checks, or with --branch the check runs and statuses of the branch's remote
      tip (resolved once at start, or --sha), until nothing is pending and every --required
      check has reported.
      --skip leaves checks out of the wait (e.g. ready-only ones on a draft, pending retarget).
      --rerun names a check whose rerun was just triggered: its red counts as pending until the
      wait has seen it pending once, so the red of the run before the trigger can't end the wait.
      Trigger the rerun with the CI's own tool: `gh run rerun` reaches Actions jobs only, so a
      Jenkins check needs the jenkins-ci skill's `jenkins-rerun <PR | build URL>`.
      Exit 0: all green. 1: some check red (named on stdout). 4: timeout (pending and
      missing named). 3: every reported check settled 15 minutes ago and a --required one
      never appeared (the names seen are printed, to catch a typo). 2: gh failed 3 polls in a row. A PR with no checks at all counts as
      pending for 5 minutes, then green when nothing it requires is left to wait for.
      On red, a PR whose head lacks commits of its base branch adds `behind: <n> commits of
      origin/<base>`: CI builds the head without merging the base, so a red outside the diff may
      be the base's, fixed there since.
"""
import argparse
import json
import subprocess
import sys
import time

GREEN = {"pass", "skipping"}
RED = {"fail", "cancel"}


def gh(*args, cwd=None):
    result = subprocess.run(["gh", *args], capture_output=True, text=True, cwd=cwd)
    return result.returncode, result.stdout, result.stderr


def required_from_rules(rules):
    names = []
    for rule in rules or []:
        if rule.get("type") == "required_status_checks":
            for check in rule.get("parameters", {}).get("required_status_checks", []):
                names.append(check["context"])
    return names


def required_from_protection(branch):
    checks = ((branch or {}).get("protection") or {}).get("required_status_checks") or {}
    return list(checks.get("contexts") or []) + [c["context"] for c in checks.get("checks") or []]


def required(base, cwd=None):
    """Raise RuntimeError when a lookup fails, since a partial list would let the wait pass early."""
    base = base.removeprefix("origin/")
    names = []
    for endpoint, parse, empty in (("rules/branches", required_from_rules, "[]"),
                                   ("branches", required_from_protection, "{}")):
        code, out, err = gh("api", f"repos/{{owner}}/{{repo}}/{endpoint}/{base}", cwd=cwd)
        if code != 0:
            raise RuntimeError(f"{endpoint}/{base}: {err.strip() or f'gh exited {code}'}")
        names += parse(json.loads(out or empty))
    return list(dict.fromkeys(names))


def evaluate(checks, required_names=(), skip=(), settled=False):
    """Return (state, details): state is green, red or pending.

    No checks at all is pending until `settled` (the grace period passed): right after a push GitHub
    has registered none yet, while a repo without CI never will.
    """
    considered = [c for c in checks if c["name"] not in skip]
    red = [c for c in considered if c["bucket"] in RED]
    pending = [c for c in considered if c["bucket"] not in GREEN | RED]
    reported = {c["name"] for c in considered}
    if not checks:
        waiting_for = [n for n in required_names if n not in skip]
        if not waiting_for and settled:
            return "green", {"red": [], "pending": [], "missing": []}
        return "pending", {"red": [], "pending": [{"name": "(no checks reported yet)"}], "missing": waiting_for}
    missing = [n for n in required_names if n not in reported and n not in skip]
    if pending or missing:
        return "pending", {"red": red, "pending": pending, "missing": missing}
    if red:
        return "red", {"red": red, "pending": [], "missing": []}
    return "green", {"red": [], "pending": [], "missing": []}


def fetch_checks(pr):
    code, out, err = gh("pr", "checks", str(pr), "--json", "name,bucket,state,link")
    if out.strip().startswith("["):
        return json.loads(out)
    if "no checks reported" in err:
        return []
    raise RuntimeError(err.strip() or f"gh pr checks exited {code}")


CHECK_RUN_BUCKETS = {"success": "pass", "skipped": "skipping", "neutral": "skipping", "cancelled": "cancel"}
STATUS_BUCKETS = {"success": "pass", "pending": "pending", "failure": "fail", "error": "fail"}


def gh_json(*args):
    code, out, err = gh("api", *args)
    if code != 0:
        raise RuntimeError(err.strip() or f"gh api exited {code}")
    return json.loads(out)


def branch_tip(branch):
    return gh_json(f"repos/{{owner}}/{{repo}}/commits/{branch}")["sha"]


def fetch_commit_checks(sha):
    runs = gh_json(f"repos/{{owner}}/{{repo}}/commits/{sha}/check-runs?per_page=100")["check_runs"]
    statuses = gh_json(f"repos/{{owner}}/{{repo}}/commits/{sha}/status")["statuses"]
    checks = []
    for run in runs:
        if run["status"] != "completed":
            bucket, state = "pending", run["status"]
        else:
            bucket, state = CHECK_RUN_BUCKETS.get(run["conclusion"], "fail"), run["conclusion"]
        checks.append({"name": run["name"], "bucket": bucket, "state": state, "link": run.get("html_url") or ""})
    for status in statuses:
        checks.append({"name": status["context"], "bucket": STATUS_BUCKETS.get(status["state"], "pending"),
                       "state": status["state"], "link": status.get("target_url") or ""})
    return checks


def drop_stale_reruns(checks, rerun, restarted):
    restarted.update(c["name"] for c in checks if c["name"] in rerun and c["bucket"] not in GREEN | RED)
    return [{**c, "bucket": "pending", "state": f"rerun not started, last {c['state']}"}
            if c["name"] in rerun and c["name"] not in restarted and c["bucket"] in RED else c
            for c in checks]


def wait(pr, required_names, skip, interval, timeout, fetch=fetch_checks, sleep=time.sleep, now=time.monotonic,
         max_errors=3, grace=300, missing_grace=900, rerun=()):
    start = now()
    restarted = set()
    deadline = start + timeout
    errors = 0
    only_missing_since = None
    while True:
        try:
            checks = drop_stale_reruns(fetch(pr), rerun, restarted)
            errors = 0
        except RuntimeError:
            errors += 1
            if errors >= max_errors:
                raise
            sleep(interval)
            continue
        t = now()
        state, details = evaluate(checks, required_names, skip, settled=t - start >= grace)
        if checks and state == "pending" and not details["pending"]:
            only_missing_since = t if only_missing_since is None else only_missing_since
            if t - only_missing_since >= missing_grace:
                return "missing", {**details, "seen": [c["name"] for c in checks]}
        else:
            only_missing_since = None
        if state != "pending" or t >= deadline:
            return state if state != "pending" else "timeout", details
        sleep(interval)


def behind(pr, run=subprocess.run):
    """(base, commits on origin/<base> the PR head lacks), or None when gh or git can't tell."""
    code, out, _ = gh("pr", "view", str(pr), "--json", "headRefOid,baseRefName")
    if code != 0:
        return None
    view = json.loads(out)
    base = view["baseRefName"]
    run(["git", "fetch", "--quiet", "origin", base], capture_output=True, text=True)
    count = run(["git", "rev-list", "--count", f"{view['headRefOid']}..origin/{base}"], capture_output=True, text=True)
    return (base, int(count.stdout)) if count.returncode == 0 else None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    req = sub.add_parser("required")
    req.add_argument("base")
    w = sub.add_parser("wait")
    w.add_argument("pr", nargs="?")
    w.add_argument("--branch", help="wait on the branch's remote tip instead of a PR")
    w.add_argument("--sha", help="with --branch: the commit to wait on")
    w.add_argument("--required", action="append", default=[], help="one check name; repeat the flag")
    w.add_argument("--skip", action="append", default=[], help="one check name; repeat the flag")
    w.add_argument("--rerun", action="append", default=[],
                   help="one check name whose rerun you triggered (Jenkins: jenkins-rerun); repeat the flag")
    w.add_argument("--interval", type=int, default=30)
    w.add_argument("--timeout", type=int, default=3600)
    args = parser.parse_args(argv)
    if args.command == "wait" and (args.pr is None) == (args.branch is None):
        parser.error("wait takes a PR number or --branch, not both")

    try:
        if args.command == "required":
            print("\n".join(required(args.base)))
            return 0
        if args.branch:
            sha = args.sha or branch_tip(args.branch)
            print(f"waiting on {args.branch} @ {sha}", file=sys.stderr)
            state, details = wait(sha, args.required, set(args.skip), args.interval, args.timeout,
                                  fetch=fetch_commit_checks, rerun=set(args.rerun))
        else:
            state, details = wait(args.pr, args.required, set(args.skip), args.interval, args.timeout,
                                  rerun=set(args.rerun))
    except RuntimeError as error:
        print(f"gh failed: {error}", file=sys.stderr)
        return 2
    print(state.upper())
    for check in details["red"]:
        print(f"red: {check['name']} ({check['state']}) {check.get('link', '')}".rstrip())
    for check in details["pending"]:
        print(f"pending: {check['name']}")
    for name in details["missing"]:
        print(f"missing: {name} (required, not reported yet)")
    if "seen" in details:
        print(f"seen: {', '.join(details['seen'])}")
    if state == "red" and args.pr:
        lag = behind(args.pr)
        if lag and lag[1]:
            print(f"behind: {lag[1]} commits of origin/{lag[0]}")
    return {"green": 0, "red": 1, "missing": 3, "timeout": 4}[state]


if __name__ == "__main__":
    sys.exit(main())
