#!/usr/bin/env python3
"""SubagentStop hook for tiered-loop (python3 stdlib only).

When a run is ACTIVE, appends one `agent_stop` event to <root>/.loop/<run>/ledger.jsonl:
label and type from the subagent's meta.json, model of the last assistant message,
tokens summed over assistant messages deduplicated by message.id, and seconds from the
first to the last transcript timestamp. Missing or malformed fields are tolerated.
Never fails: any problem exits 0 silently.
"""
import fcntl
import json
import os
import re
import sys
import time
from datetime import datetime

RUN_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
MAX_SCANS = 6
RESCAN_DELAY = 0.25
TOKEN_FIELDS = {
    "input": "input_tokens",
    "output": "output_tokens",
    "cache_read": "cache_read_input_tokens",
    "cache_write": "cache_creation_input_tokens",
}


def find_root(start):
    d = os.path.realpath(start)
    while True:
        if os.path.isdir(os.path.join(d, ".loop")):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def read_active(loop_dir):
    try:
        with open(os.path.join(loop_dir, "ACTIVE"), encoding="utf-8") as f:
            run_id = f.read().strip()
    except OSError:
        return None
    return run_id if RUN_ID_RE.match(run_id) else None


def load_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            value = json.load(f)
    except Exception:
        return None
    return value if isinstance(value, dict) else None


def number(value):
    if isinstance(value, bool):
        return 0
    return value if isinstance(value, (int, float)) else 0


def parse_ts(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def scan_transcript(path):
    """Return (model, tokens, seconds, found) for a subagent transcript (JSONL).

    found is True when at least one assistant usage record was read.
    """
    model = None
    usage_by_message = {}  # dedupe key -> max per usage field
    first_ts = None
    last_ts = None
    try:
        f = open(path, encoding="utf-8", errors="replace")
    except OSError:
        f = None
    if f is not None:
        with f:
            for index, line in enumerate(f):
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                ts = parse_ts(obj.get("timestamp"))
                if ts is not None:
                    first_ts = ts if first_ts is None else min(first_ts, ts)
                    last_ts = ts if last_ts is None else max(last_ts, ts)
                msg = obj.get("message")
                if not isinstance(msg, dict):
                    continue
                if obj.get("type") != "assistant" and msg.get("role") != "assistant":
                    continue
                if isinstance(msg.get("model"), str):
                    model = msg["model"]
                usage = msg.get("usage")
                if not isinstance(usage, dict):
                    continue
                key = msg.get("id") if isinstance(msg.get("id"), str) else ("line", index)
                seen = usage_by_message.setdefault(key, {})
                for name, field in TOKEN_FIELDS.items():
                    seen[name] = max(seen.get(name, 0), number(usage.get(field)))
    tokens = {name: 0 for name in TOKEN_FIELDS}
    for seen in usage_by_message.values():
        for name in TOKEN_FIELDS:
            tokens[name] += seen.get(name, 0)
    seconds = round(last_ts - first_ts, 1) if first_ts is not None and last_ts is not None else 0
    return model, tokens, seconds, bool(usage_by_message)


def has_tool_use(line, tool_use_id):
    """True when one JSONL line holds a tool_use content block whose id is tool_use_id."""
    try:
        obj = json.loads(line)
    except ValueError:
        return False
    msg = obj.get("message") if isinstance(obj, dict) else None
    content = msg.get("content") if isinstance(msg, dict) else None
    if not isinstance(content, list):
        return False
    return any(isinstance(b, dict) and b.get("type") == "tool_use" and b.get("id") == tool_use_id
               for b in content)


def find_parent(transcript, tool_use_id):
    """Label of the sibling subagent whose transcript spawned this agent, else "main".

    Scans the sibling agent-*.jsonl files of the same subagents/ dir (not the agent itself)
    for a tool_use block whose id equals tool_use_id. A cheap substring test runs first;
    the JSON check confirms it. The parent label is that sibling's meta description.
    """
    if not isinstance(tool_use_id, str) or not tool_use_id:
        return "main"
    subdir = os.path.dirname(transcript)
    own = os.path.realpath(transcript)
    try:
        names = sorted(os.listdir(subdir))
    except OSError:
        return "main"
    for name in names:
        if not (name.startswith("agent-") and name.endswith(".jsonl")):
            continue
        path = os.path.join(subdir, name)
        if os.path.realpath(path) == own:
            continue
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        if tool_use_id not in text:
            continue
        if not any(has_tool_use(line, tool_use_id) for line in text.splitlines() if tool_use_id in line):
            continue
        meta = load_json(path[: -len(".jsonl")] + ".meta.json") or {}
        description = meta.get("description")
        if isinstance(description, str) and description:
            return description
        return "main"
    return "main"


def file_size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return None


def scan_settled(path):
    """Scan a transcript that SubagentStop may fire before it is fully flushed.

    Rescans (0.25s apart, at most MAX_SCANS times) while no assistant usage is found
    or the file size changed since the previous scan. Stops early once usage is found
    and the size is unchanged between two consecutive scans. A missing transcript is
    scanned once, without sleeping.
    """
    if not os.path.isfile(path):
        return scan_transcript(path)
    result = None
    prev_size = None
    for attempt in range(MAX_SCANS):
        size = file_size(path)
        result = scan_transcript(path)
        if result[3] and prev_size is not None and size == prev_size:
            break
        prev_size = size
        if attempt < MAX_SCANS - 1:
            time.sleep(RESCAN_DELAY)
    return result


def append_event(loop_dir, run_id, record):
    try:
        run_dir = os.path.join(loop_dir, run_id)
        os.makedirs(run_dir, exist_ok=True)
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
    try:
        data = json.load(sys.stdin)
    except Exception:
        return
    if not isinstance(data, dict):
        return

    cwd = data.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        cwd = os.getcwd()
    root = find_root(cwd)
    if root is None:
        return
    loop_dir = os.path.join(root, ".loop")
    run_id = read_active(loop_dir)
    if run_id is None:
        return

    label = None
    parent = "main"
    agent_type = data.get("agent_type")
    depth = None
    parent_tool_use = None
    model = None
    tokens = {name: 0 for name in TOKEN_FIELDS}
    seconds = 0

    transcript = data.get("agent_transcript_path")
    if isinstance(transcript, str) and transcript.endswith(".jsonl"):
        meta = load_json(transcript[: -len(".jsonl")] + ".meta.json") or {}
        label = meta.get("description")
        agent_type = meta.get("agentType") or agent_type
        depth = meta.get("spawnDepth")
        parent_tool_use = meta.get("toolUseId")
        parent = find_parent(transcript, parent_tool_use)
        model, tokens, seconds, _found = scan_settled(transcript)
        model = model or meta.get("model")

    record = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "run_id": run_id,
        "event": "agent_stop",
        "agent_id": data.get("agent_id"),
        "label": label,
        "type": agent_type,
        "model": model,
        "depth": depth,
        "parent_tool_use": parent_tool_use,
        "parent": parent,
        "tokens": tokens,
        "seconds": seconds,
    }
    append_event(loop_dir, run_id, record)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
