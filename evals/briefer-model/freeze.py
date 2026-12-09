#!/usr/bin/env python3
"""Freeze past megamoind briefer runs into bench cases.

A case holds what the original briefer saw, so a replay can't read what came after it:
the ticket as its tool calls returned it (the orchestrator later writes the round's decisions
into the ticket's description), and the base branch's SHA when the run started.

Usage: freeze.py <run-id> ...   (run ids as in metrics.jsonl, e.g. PD-123-20260101090000)
env: CASES (default ~/.skill-docs/megamoind/briefer-bench/cases), PROJECTS (default ~/.claude/projects)

Per case it writes case.json, ticket.md, reference-brief.md (the original briefer's draft, for
the checklist author only) and gold.md (the merged PRs' titles, bodies and files). checklist.json
is written by hand from ticket.md and gold.md, before any arm runs.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

HOME = Path.home()
CASES = Path(os.environ.get("CASES", HOME / ".skill-docs/megamoind/briefer-bench/cases"))
PROJECTS = Path(os.environ.get("PROJECTS", HOME / ".claude/projects"))
METRICS = HOME / ".skill-docs/megamoind/metrics.jsonl"
TICKET_TOOL = re.compile(r"clickup_get_task")
GH_ISSUE = re.compile(r"\bgh issue view\b")
PROMPT_REPO = re.compile(r"Repo: (/\S+)")


def entries(path: Path):
    rows = []
    with path.open() as f:
        for line in f:
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


def text(content) -> str:
    if isinstance(content, str):
        return content
    parts = []
    for block in content or []:
        if block.get("type") == "text":
            parts.append(block["text"])
        elif block.get("type") == "tool_result":
            parts.append(text(block.get("content")))
    return "\n".join(parts)


def tool_calls(path: Path):
    uses, results = {}, {}
    for d in entries(path):
        content = (d.get("message") or {}).get("content")
        if d.get("type") == "assistant":
            for b in content or []:
                if b.get("type") == "tool_use":
                    uses[b["id"]] = b
        elif d.get("type") == "user" and isinstance(content, list):
            for b in content:
                if b.get("type") == "tool_result":
                    results[b["tool_use_id"]] = text(b.get("content"))
    return [(u, results.get(i, "")) for i, u in uses.items()]


def briefer_transcript(run: str) -> Path:
    tag = f"megamoind-run: {run} role=briefer"
    hits = subprocess.run(["grep", "-rlF", "--include=*.jsonl", tag, str(PROJECTS)], capture_output=True, text=True).stdout.split()
    for hit in hits:
        # Other agents (the retro) quote the tag; only the briefer's own prompt starts with it.
        if "/subagents/" in hit and first_prompt(Path(hit)).lstrip().startswith(tag):
            return Path(hit)
    sys.exit(f"{run}: no briefer transcript under {PROJECTS}")


def first_prompt(path: Path) -> str:
    for d in entries(path):
        if d.get("type") == "user":
            return text((d.get("message") or {}).get("content"))
    return ""


def final_brief(calls) -> str:
    brief = ""
    for use, _ in calls:
        inp = use["input"]
        if "brief" not in str(inp.get("file_path", "")):
            continue
        if use["name"] == "Write":
            brief = inp["content"]
        elif use["name"] == "Edit" and inp.get("old_string") in brief:
            count = -1 if inp.get("replace_all") else 1
            brief = brief.replace(inp["old_string"], inp["new_string"], count)
    return brief


def sh(cmd, cwd=None) -> str:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def merged_prs(ticket: str, repo: Path):
    slug = sh(["gh", "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"], repo)
    found = json.loads(sh(["gh", "pr", "list", "-R", slug, "--state", "merged", "--search", f"{ticket} in:head",
                           "--json", "number,title,body,headRefName,files"]))
    return [p for p in found if p["headRefName"].startswith(ticket)]


def freeze(run: str, metrics: dict):
    meta = metrics[run]
    ticket = meta["ticket"]
    transcript = briefer_transcript(run)
    calls = tool_calls(transcript)
    prompt = first_prompt(transcript)
    # metrics.jsonl records the orchestrator's cwd, which can be another repo; the briefer's prompt names the real one.
    named = PROMPT_REPO.search(prompt)
    repo = Path(sh(["git", "rev-parse", "--show-toplevel"], named.group(1) if named else meta["repo"]))
    default = sh(["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"], repo)
    base = sh(["git", "rev-list", "-1", f"--before={meta['start']}", default], repo)

    out = CASES / ticket
    out.mkdir(parents=True, exist_ok=True)
    fetched = [(u, r) for u, r in calls
               if TICKET_TOOL.search(u["name"]) or (u["name"] == "Bash" and GH_ISSUE.search(u["input"].get("command", "")))]
    (out / "ticket.md").write_text("\n\n".join(f"### {u['name']} {json.dumps(u['input'])}\n\n{r}" for u, r in fetched))
    (out / "reference-brief.md").write_text(final_brief(calls))
    prs = merged_prs(ticket, repo)
    (out / "gold.md").write_text("\n\n".join(
        f"## PR #{p['number']}: {p['title']} ({p['headRefName']})\n\n{p['body']}\n\nFiles:\n" + "\n".join(f"- {f['path']}" for f in p["files"])
        for p in prs))
    request = re.search(r"User's request[^\n]*", prompt)
    (out / "case.json").write_text(json.dumps({
        "run": run, "ticket": ticket, "repo": str(repo), "base": base, "start": meta["start"],
        "request": request.group(0) if request else f"/megamoind {ticket}",
        "prs": [p["number"] for p in prs], "transcript": str(transcript),
    }, indent=1))
    print(f"{ticket}: base {base[:10]}, {len(fetched)} ticket fetches, PRs {[p['number'] for p in prs]} -> {out}")


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    metrics = {}
    for d in entries(METRICS):
        metrics[d["run"]] = d
    for run in sys.argv[1:]:
        freeze(run, metrics)


if __name__ == "__main__":
    main()
