#!/usr/bin/env python3
"""SessionStart hook (matcher resume|compact) for tiered-loop (python3 stdlib only).

Prints a short status and the re-read instruction only when <root>/.loop/ACTIVE names a run.
Prints nothing otherwise. Never fails.
"""
import json
import os
import re
import sys

RUN_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def find_root(start):
    d = os.path.realpath(start)
    while True:
        if os.path.isdir(os.path.join(d, ".loop")):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def main():
    try:
        data = json.load(sys.stdin)
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    cwd = data.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        cwd = os.getcwd()

    root = find_root(cwd)
    if root is None:
        return
    loop_dir = os.path.join(root, ".loop")
    try:
        with open(os.path.join(loop_dir, "ACTIVE"), encoding="utf-8") as f:
            run_id = f.read().strip()
    except OSError:
        return
    if not RUN_ID_RE.match(run_id):
        return

    lines = [f"tiered-loop run {run_id} is ACTIVE ({os.path.join(loop_dir, run_id)})."]
    try:
        with open(os.path.join(loop_dir, run_id, "status.json"), encoding="utf-8") as f:
            status = json.load(f)
        tracks = status.get("tracks") if isinstance(status, dict) else None
        if isinstance(tracks, dict):
            for name in sorted(tracks):
                info = tracks[name] if isinstance(tracks[name], dict) else {}
                lines.append(
                    f"  {name}: round {info.get('round')} attempt {info.get('attempt')} "
                    f"verdict {info.get('verdict')}"
                )
    except Exception:
        pass
    lines.append(
        f"Re-read .loop/{run_id}/plan.md, criteria.json, status.json before acting."
    )
    sys.stdout.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
