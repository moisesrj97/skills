#!/usr/bin/env python3
"""Fail when `npx skills add <repo> --list` doesn't discover every skill, e.g. one whose frontmatter
isn't valid YAML, which `npx skills` skips with only a warning.

Usage: check_skills.py [--repo <dir>]
Exit 0: every skills/*/*/SKILL.md is discovered. 1: the skipped ones and the counts are printed.
"""
import argparse
import re
import subprocess
import sys
from pathlib import Path

ANSI = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")
FOUND = re.compile(r"Found (\d+) skills?")


def problems(output, expected):
    text = ANSI.sub("", output)
    skipped = [line.strip() for line in text.splitlines() if "SKILL_SKIPPED" in line]
    found = FOUND.search(text)
    count = int(found.group(1)) if found else 0
    if count != expected:
        skipped.append(f"discovered {count} skills, expected {expected}")
    return skipped


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", default=Path(__file__).resolve().parent.parent, type=Path)
    args = parser.parse_args(argv)
    expected = len(list(args.repo.glob("skills/*/*/SKILL.md")))
    result = subprocess.run(["npx", "-y", "skills", "add", str(args.repo), "--list"],
                            capture_output=True, text=True, stdin=subprocess.DEVNULL)
    found = problems(result.stdout + result.stderr, expected)
    if result.returncode != 0:
        found.append(f"npx skills exited {result.returncode}")
    for line in found:
        print(line)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
