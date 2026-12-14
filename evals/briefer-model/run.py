#!/usr/bin/env python3
"""Briefer model bench: megamoind's step-0 briefer on Opus vs Sonnet, replayed on frozen past runs.

Cases come from freeze.py. Each arm runs the current BRIEF.md in `claude -p` with the case's
frozen ticket and base SHA and no MCP servers, so the tracker can't hand it what happened after
the original run (the round's decisions written into the ticket). Tool rules can't be narrowed:
when managed settings set allowManagedPermissionRulesOnly, `claude -p` ignores --allowedTools and
--disallowedTools. Each arm runs in the user's own permission mode, as a real briefer does, and
the prompt keeps it off gh, `but`, the working tree and the app. Runs go under ~/.cache, away from
the cases dir, whose gold.md and reference-brief.md hold the answers.

Scoring per brief:
  checklist  a blind Opus judge scores the case's checklist.json (1 / 0.5 / 0) and lists claims
             the brief presents as checked that are false at the base
  citations  each `path:line` the brief cites must exist at the base (mechanical)
  cost       cost, cache read, output tokens, turns and minutes from `claude -p`'s JSON

Usage: run.py [ticket ...]
env: CASES (default ~/.skill-docs/megamoind/briefer-bench/cases), RUNS (default 2), WORKERS (default 4),
  ARMS (default opus,sonnet), OUT (default ~/.cache/briefer-bench/runs/<timestamp>; an earlier one keeps
  its finished arms and judges and runs the rest)
One run per arm is noise: compare each arm's range, and when they overlap the bench can't separate them.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HOME = Path.home()
CASES = Path(os.environ.get("CASES", HOME / ".skill-docs/megamoind/briefer-bench/cases"))
RUNS = int(os.environ.get("RUNS", "2"))
WORKERS = int(os.environ.get("WORKERS", "4"))
ARMS = os.environ.get("ARMS", "opus,sonnet").split(",")
MODELS = {"opus": "claude-opus-5-5", "sonnet": "claude-sonnet-5-5", "haiku": "claude-haiku-5-5"}
JUDGE = "claude-opus-5-5"
SKILL_DIR = Path(__file__).resolve().parents[2] / "skills/engineering/megamoind"
TIMEOUT = 2700
SCORES = {"pass": 1.0, "partial": 0.5, "fail": 0.0}

CITATION = re.compile(r"([\w./@-]*[\w-]\.[a-zA-Z]{1,5}):(\d+)(?:-(\d+))?")
NO_MCP = '{"mcpServers":{}}'


def sh(cmd, cwd=None, **kw):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, **kw)


def claude(prompt: str, model: str, cwd: Path, write_dir: Path) -> dict:
    cmd = ["claude", "-p", "--model", model, "--output-format", "json",
           "--strict-mcp-config", "--mcp-config", NO_MCP, "--add-dir", str(write_dir)]
    started = time.time()
    proc = sh(cmd, cwd, input=prompt, timeout=TIMEOUT)
    try:
        result = json.loads(proc.stdout)
    except json.JSONDecodeError:
        result = {"is_error": True, "result": proc.stdout[-2000:], "stderr": proc.stderr[-2000:]}
    result["wall_seconds"] = round(time.time() - started)
    return result


def briefer_prompt(case: dict, run_dir: Path) -> str:
    sha = case["base"]
    return f"""megamoind-run: bench-{case['ticket']} role=briefer

Brief path: {run_dir}/brief.md
Ticket: {case['ticket']}. It is already fetched: {run_dir}/ticket.md holds every tracker answer as it was when this run started. Read it instead of fetching; the tracker's tools aren't available.
Branch: not created yet; propose `{case['ticket']}-<short-kebab>` (2-5 words, no slash).
Base: {sha}, the default branch when this run started. Read code only as it is there (`git show {sha}:<file>`, `git grep <pattern> {sha}`): the working tree and every other branch are later than this run.
Skill folder: {SKILL_DIR}
Repo: {case['repo']}
{case['request']}

You are the briefer. Read {SKILL_DIR}/BRIEF.md before anything else and follow it.

This run replays a past one, so exactly these parts of BRIEF.md change: skip `preflight.py`, `but` and `gh`, and write "skipped (bench)" for the Base, CODEOWNERS, Required checks and Evidence media items. Don't start the app, tests or LLM calls: where BRIEF.md asks for a run, put its script and checklist in the draft for the orchestrator. Every other part of BRIEF.md runs as written, its Skill calls and the Minimoi item included. Write nothing outside {run_dir}.

Your report goes to {run_dir}/brief.md, starting with `Head: {sha}` and ending in `END OF REPORT`. A HITL question goes into the report and ends your turn instead of being asked.
"""


def judge_prompt(case: dict, case_dir: Path, brief: str) -> str:
    return f"""You score one implementation brief against a checklist. The brief was written before any code, from the ticket below and the code at commit {case['base']} of the repo in your working directory. The checklist was written from what the change that later merged needed.

For each checklist item answer pass (the brief states it, or proposes it as the plan or as a HITL question with that option recommended), partial (mentioned but vague, conditional, or only half of it) or fail (absent or contradicted). Quote the brief's words that decide it.

Then list the brief's false claims: statements it presents as checked (a file:line, a behaviour "X does Y", a cause) that are wrong at commit {case['base']}. Check each suspicious one with `git show {case['base']}:<file>` or `git grep <pattern> {case['base']}`. A claim marked "unverified" is not false. Don't list style issues or missing items.

Answer with only this JSON:
{{"items": [{{"id": "<id>", "verdict": "pass|partial|fail", "quote": "<brief words or empty>"}}], "false_claims": [{{"claim": "<brief words>", "why": "<what the code shows, with file:line>"}}]}}

## Ticket

{(case_dir / 'ticket.md').read_text()}

## Checklist

{(case_dir / 'checklist.json').read_text()}

## Brief

{brief}
"""


def parse_json(text: str) -> dict | None:
    match = re.search(r"\{.*\}", text or "", re.S)
    if not match:
        return None
    try:
        return json.loads(match.group(0))
    except json.JSONDecodeError:
        return None


def check_citations(brief: str, repo: Path, sha: str) -> dict:
    files = sh(["git", "ls-tree", "-r", "--name-only", sha], repo).stdout.split("\n")
    lines_of = {}
    valid, invalid = 0, []
    for path, start, end in set(CITATION.findall(brief)):
        last = int(end or start)
        candidates = [f for f in files if f == path or f.endswith("/" + path.lstrip("./"))]
        ok = False
        for f in candidates:
            if f not in lines_of:
                lines_of[f] = sh(["git", "show", f"{sha}:{f}"], repo).stdout.count("\n") + 1
            ok = ok or lines_of[f] >= last
        if ok:
            valid += 1
        else:
            invalid.append(f"{path}:{start}" + (f"-{end}" if end else ""))
    return {"valid": valid, "total": valid + len(invalid), "invalid": sorted(invalid)}


def score(judged: dict | None, checklist: list[dict]) -> dict:
    verdicts = {i["id"]: SCORES.get(i.get("verdict"), 0.0) for i in (judged or {}).get("items", [])}
    out = {"core": 0.0, "insight": 0.0, "core_max": 0, "insight_max": 0}
    for item in checklist:
        out[item["kind"]] += verdicts.get(item["id"], 0.0)
        out[item["kind"] + "_max"] += 1
    out["false_claims"] = len((judged or {}).get("false_claims", []))
    return out


def run_one(case_dir: Path, arm: str, n: int, out: Path) -> dict:
    case = json.loads((case_dir / "case.json").read_text())
    repo = Path(case["repo"])
    run_dir = out / case["ticket"] / f"{arm}-{n}"
    run_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy(case_dir / "ticket.md", run_dir / "ticket.md")

    result_file = run_dir / "result.json"
    if not result_file.exists():
        result = claude(briefer_prompt(case, run_dir), MODELS[arm], repo, run_dir)
        result_file.write_text(json.dumps(result, indent=1))
    result = json.loads(result_file.read_text())
    brief_file = run_dir / "brief.md"
    brief = brief_file.read_text() if brief_file.exists() else ""

    judge_file = run_dir / "judge.json"
    if brief and not judge_file.exists():
        verdict = claude(judge_prompt(case, case_dir, brief), JUDGE, repo, run_dir)
        judge_file.write_text(json.dumps({"raw": verdict.get("result"), "parsed": parse_json(verdict.get("result"))}, indent=1))
    judged = json.loads(judge_file.read_text())["parsed"] if judge_file.exists() else None

    checklist = json.loads((case_dir / "checklist.json").read_text())
    usage = result.get("usage") or {}
    row = {
        "ticket": case["ticket"], "arm": arm, "run": n,
        "finished": brief.rstrip().endswith("END OF REPORT"),
        **score(judged, checklist),
        "citations": check_citations(brief, repo, case["base"]) if brief else {"valid": 0, "total": 0, "invalid": []},
        "cost_usd": result.get("total_cost_usd"),
        "cache_read": usage.get("cache_read_input_tokens"),
        "output": usage.get("output_tokens"),
        "turns": result.get("num_turns"),
        "minutes": round(result.get("wall_seconds", 0) / 60, 1),
    }
    (run_dir / "row.json").write_text(json.dumps(row, indent=1))
    print(f"{case['ticket']} {arm}-{n}: core {row['core']}/{row['core_max']} insight {row['insight']}/{row['insight_max']} "
          f"false {row['false_claims']} cites {row['citations']['valid']}/{row['citations']['total']} "
          f"${row['cost_usd']} {row['minutes']}m", flush=True)
    return row


def arm_totals(rows: list[dict]) -> dict:
    """Per arm and run index, sum over cases, so each arm gets one total per independent run."""
    totals = {}
    for r in rows:
        t = totals.setdefault(r["arm"], {}).setdefault(r["run"], {
            "core": 0.0, "insight": 0.0, "false_claims": 0, "cites_valid": 0, "cites_total": 0,
            "cost_usd": 0.0, "cache_read": 0, "minutes": 0.0, "unfinished": 0})
        t["core"] += r["core"]
        t["insight"] += r["insight"]
        t["false_claims"] += r["false_claims"]
        t["cites_valid"] += r["citations"]["valid"]
        t["cites_total"] += r["citations"]["total"]
        t["cost_usd"] += r["cost_usd"] or 0
        t["cache_read"] += r["cache_read"] or 0
        t["minutes"] += r["minutes"]
        t["unfinished"] += not r["finished"]
    return totals


def overlaps(a: list[float], b: list[float]) -> bool:
    return max(min(a), min(b)) <= min(max(a), max(b))


def report(rows: list[dict]) -> str:
    totals = arm_totals(rows)
    metrics = ["core", "insight", "false_claims", "cites_valid", "cost_usd", "cache_read", "minutes", "unfinished"]
    lines = ["metric".ljust(14) + "".join(arm.ljust(26) for arm in totals)]
    for m in metrics:
        cells = []
        for arm in totals:
            values = [run[m] for run in totals[arm].values()]
            cells.append(f"{min(values):.2f}–{max(values):.2f}".ljust(26))
        lines.append(m.ljust(14) + "".join(cells))
    if len(totals) == 2:
        a, b = totals.values()
        for m in ("core", "insight", "false_claims"):
            sep = "overlap: the bench can't separate the arms" if overlaps([r[m] for r in a.values()], [r[m] for r in b.values()]) else "separated"
            lines.append(f"{m}: {sep}")
    return "\n".join(lines)


def main():
    wanted = set(sys.argv[1:])
    cases = sorted(d for d in CASES.iterdir() if (d / "checklist.json").exists() and (not wanted or d.name in wanted))
    if not cases:
        sys.exit(f"no case with a checklist.json under {CASES}")
    out = Path(os.environ.get("OUT") or HOME / ".cache/briefer-bench/runs" / time.strftime("%Y%m%d-%H%M%S"))
    out.mkdir(parents=True, exist_ok=True)
    print(f"{len(cases)} cases × {ARMS} × {RUNS} runs -> {out}", flush=True)
    jobs = [(c, arm, n) for n in range(1, RUNS + 1) for c in cases for arm in ARMS]
    with ThreadPoolExecutor(WORKERS) as pool:
        rows = list(pool.map(lambda j: run_one(*j, out), jobs))
    (out / "rows.json").write_text(json.dumps(rows, indent=1))
    text = report(rows)
    (out / "report.txt").write_text(text)
    print(text)


if __name__ == "__main__":
    main()
