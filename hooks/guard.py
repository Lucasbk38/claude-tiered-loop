#!/usr/bin/env python3
"""PreToolUse guard for tiered-loop (python3 stdlib only).

- loop-reviewer may write only <root>/.loop/<run>/briefs/, reports/, regression/ and
  review-*.json. loop-auditor / loop-auditor-opus may write only <root>/.loop/<run>/audit-*.md
  and audit-*.json. Anything else is denied, including criteria.json, plan.md, ledger.jsonl,
  status.json and .loop/ACTIVE.
- The main session (no agent_id) is never blocked and has no line limit. While
  <root>/.loop/ACTIVE exists, each of its writes outside .loop/ is allowed and appended to
  the run ledger as a `direct` event {ts, run_id, event, path, tool, lines}, so every
  orchestrator edit stays visible to status and audit. lines = sum of
  max(lines(old), lines(new)) for Edit/MultiEdit, content lines for Write, 0 for NotebookEdit.
- Workers and other subagents are allowed and not logged.
- TIERED_LOOP_GUARD=off disables the guard. Malformed input is always allowed.

A deny is printed as JSON on stdout with exit 0. Anything else exits 0 silently.
"""
import fcntl
import json
import os
import re
import sys
import time

GUARDED_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit")
RUN_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
REVIEWER_DIRS = ("briefs", "reports", "regression")
REVIEWER_FILE_RE = re.compile(r"^review-[^/]+\.json$")
AUDITOR_FILE_RE = re.compile(r"^audit-[^/]+\.(md|json)$")
REVIEWER_SCOPE = "<run>/briefs/, <run>/reports/, <run>/regression/ and <run>/review-*.json"
AUDITOR_SCOPE = "<run>/audit-*.md and <run>/audit-*.json"
RUNNER_SCOPE = "nothing (the runner never writes files)"


def deny(reason):
    out = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }
    sys.stdout.write(json.dumps(out))
    sys.stdout.flush()
    sys.exit(0)


def find_root(start):
    """Nearest ancestor of start (inclusive) that contains a .loop directory."""
    d = os.path.realpath(start)
    while True:
        if os.path.isdir(os.path.join(d, ".loop")):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def is_inside(path, directory):
    return path == directory or path.startswith(directory.rstrip(os.sep) + os.sep)


def restricted_scope(agent_type):
    """(allowed-check, scope text) for a restricted agent type, or None when not restricted."""
    if agent_type.endswith("loop-reviewer"):
        return reviewer_allows, REVIEWER_SCOPE
    if agent_type.endswith(("loop-auditor", "loop-auditor-opus")):
        return auditor_allows, AUDITOR_SCOPE
    if agent_type.endswith("loop-runner"):
        return runner_allows, RUNNER_SCOPE
    return None


def runner_allows(parts):
    """The runner has no Write/Edit tools; deny everything if it ever gets one."""
    return False


def reviewer_allows(parts):
    """parts = path relative to .loop/, split on separators: [<run>, ...]."""
    if len(parts) >= 3 and parts[1] in REVIEWER_DIRS:
        return True
    return len(parts) == 2 and REVIEWER_FILE_RE.match(parts[1]) is not None


def auditor_allows(parts):
    return len(parts) == 2 and AUDITOR_FILE_RE.match(parts[1]) is not None


def count_lines(text):
    return len(text.splitlines())


def changed_size(old, new):
    if not isinstance(old, str) or not isinstance(new, str):
        return 0
    return max(count_lines(old), count_lines(new))


def direct_size(tool, tin):
    """Changed-line count of a main-session write, for the `direct` ledger event."""
    if tool == "Write":
        content = tin.get("content")
        return count_lines(content) if isinstance(content, str) else 0
    if tool == "Edit":
        return changed_size(tin.get("old_string"), tin.get("new_string"))
    if tool == "MultiEdit":
        edits = tin.get("edits")
        if not isinstance(edits, list):
            return 0
        total = 0
        for edit in edits:
            if isinstance(edit, dict):
                total += changed_size(edit.get("old_string"), edit.get("new_string"))
        return total
    return 0  # NotebookEdit: logged, size not measured


def read_active(loop_dir):
    """Content of <loop_dir>/ACTIVE (stripped), or None when there is no active run."""
    try:
        with open(os.path.join(loop_dir, "ACTIVE"), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return None


def log_direct(base, loop_dir, run_id, path, size, tool):
    if not RUN_ID_RE.match(run_id):
        return
    try:
        run_dir = os.path.join(loop_dir, run_id)
        os.makedirs(run_dir, exist_ok=True)
        record = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "run_id": run_id,
            "event": "direct",
            "path": os.path.relpath(path, base),
            "tool": tool,
            "lines": size,
        }
        with open(os.path.join(run_dir, "ledger.jsonl"), "a", encoding="utf-8") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                f.write(json.dumps(record) + "\n")
                f.flush()
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)
    except Exception:
        pass


def main():
    if os.environ.get("TIERED_LOOP_GUARD") == "off":
        return
    try:
        data = json.load(sys.stdin)
    except Exception:
        return
    if not isinstance(data, dict):
        return

    tool = data.get("tool_name")
    if tool not in GUARDED_TOOLS:
        return
    tin = data.get("tool_input")
    if not isinstance(tin, dict):
        return
    raw = tin.get("notebook_path") if tool == "NotebookEdit" else tin.get("file_path")
    if not isinstance(raw, str) or not raw:
        return

    cwd = data.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        cwd = os.getcwd()
    path = os.path.realpath(os.path.join(cwd, raw))

    # The run root is found from the target path first: subagents keep the session's
    # cwd, which may be a different project than the one the run lives in.
    root = find_root(os.path.dirname(path)) or find_root(cwd)
    base = root if root else os.path.realpath(cwd)
    loop_dir = os.path.realpath(os.path.join(base, ".loop"))
    inside = is_inside(path, loop_dir)

    agent_type = data.get("agent_type")
    scope = restricted_scope(agent_type) if isinstance(agent_type, str) else None
    if scope is not None:
        allowed, scope_text = scope
        parts = os.path.relpath(path, loop_dir).split(os.sep) if inside else []
        if not inside or not allowed(parts):
            deny(
                f"tiered-loop: {agent_type} may write only {scope_text} inside {loop_dir}; "
                f"write to {path} denied."
            )
        return

    if data.get("agent_id"):
        return  # workers and other subagents are not restricted

    # Main session from here on: never blocked, logged while a run is active.
    run_id = read_active(loop_dir)
    if run_id is None or inside:
        return
    log_direct(base, loop_dir, run_id, path, direct_size(tool, tin), tool)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        pass
    sys.exit(0)
