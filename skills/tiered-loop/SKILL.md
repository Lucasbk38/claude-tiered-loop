---
name: tiered-loop
description: Verified worker loop. Use only when asked explicitly (/tiered-loop, "tiered loop", "review loop", "loop until it passes", "audit") or for multi-track code work with executable checks.
---

# tiered-loop (orchestrator playbook)

You are the orchestrator: the main session, the planner and the judge. There are two modes.

- **lite (default)**: you write the criteria (each with an executable `verify` command), write one short brief per track, launch `tiered-loop:loop-worker` agents directly (Haiku by default, `model="sonnet"` for non-trivial code), and gate with `loopctl verify`. No reviewer, no runner, no blind audit. `close` succeeds as soon as you are satisfied that `verify` passes.
- **full (opt-in)**: runner, reviewer lanes and a blind audit, as described from "Full mode" below. Use it only when the user asks (`full`, `--review`, `--audit`, "review loop", "audit") or the stakes are high (security, data loss, money, public release). `--review` adds reviewer lanes, `--audit` adds the blind audit; `full` means both.

Why lite is the default: measured runs showed the reviewer lanes and the blind audit cost 17-39% of a run and caught no real defect on product code; once, a grep-only criterion made a worker change code just to satisfy the grep. The valuable part is the restricted-tool `loop-worker` (about 9.6k tokens of starting context, against about 31k for general-purpose) plus criteria that actually execute the code.

## Lite mode procedure

1. `loopctl init <run_id> --goal "..."` (lite is the default; `--mode full` records full mode).
2. Write `.loop/<run_id>/criteria.json` first (see Step 2 below). Every behaviour criterion needs an executable `verify` (test runner, build, compiler, linter, or a script that runs the code). A grep/`test -f`/`ls` check proves text exists, not that the code works, and `loopctl` prints a WARNING for it. Never write a criterion that a worker can satisfy by changing code only to match a grep.
3. Write a brief per track (`references/brief.md`, 30 lines or fewer; `brief-check` validates it) at `.loop/<run_id>/briefs/<label>.md`, then launch `Agent(subagent_type="tiered-loop:loop-worker", model=<haiku|sonnet>, description="work·T1#1.1", prompt="brief path ...")`. Independent tracks go in parallel in one message; dependent tracks wait. Never use `general-purpose`.
4. Run `loopctl verify`. On failure, read the output, fix the brief with the failing evidence and launch a fresh worker (`fix·T1#1.2`, never reuse one), within `max_iterations`. Check `loopctl budget` (exit 2 = exhausted) and `loopctl stall` (STOP = change the approach, do not relaunch the same brief).
5. When `verify` exits 0, run `loopctl close` (optionally `tree` and `tokens` first) and report what passed and the budget used. No audit is needed.

**Full mode** (`full`, `--review`, `--audit`): read `references/full-mode.md` before planning. It holds the runner, lanes, checkpoints, regressions, overrule and delegation rules. Steps 1, 2 and 7 below apply to both modes.

## Where things live

- `loopctl` is the only state tool: `${CLAUDE_PLUGIN_ROOT}/skills/tiered-loop/scripts/loopctl.py`. Shell state does not persist between Bash calls, so write the full path in each command. If the variable is empty in Bash, locate the script with `ls ~/.claude/plugins/**/skills/tiered-loop/scripts/loopctl.py` (or `find ~/.claude/plugins -path '*skills/tiered-loop/scripts/loopctl.py' | head -1`) and use that path.
- Run state is `.loop/<run_id>/` in the project root. `.loop/ACTIVE` holds the current run id while a run is open.
- Only use the `loopctl` subcommands and flags listed below or in `references/protocol.md`. Do not invent others.

**Tier overrides.** The default tiers are in `criteria.json`. To change one for a single agent, pass the Agent tool's `model` parameter (for example `model="opus"` on a reviewer) (`model="opus"` on `tiered-loop:loop-auditor` for a hard audit). Write the reason for any override in `plan.md`, so the choice can be checked later.

**Light design.** For small runs, use native subagents only: no tmux panes, no external CLI. The state tool is `loopctl.py`, which runs on python3 stdlib alone.

Read a reference only when the step needs it:

| Read this | When |
|---|---|
| `references/protocol.md` | Once, before `init`: run-state layout, roles, round and attempt semantics, exit codes |
| `references/criteria.schema.json` | Before writing `criteria.json`; `init` and `verify` check the file against it |
| `references/naming.md` | Before naming any agent (labels are the visible names) |
| `references/brief.md` | When a reviewer writes a brief, or you need to check one with `brief-check` |
| `references/audit.md` | Before launching an audit, or to read an audit result |
| `references/review.schema.json` | When a review or audit JSON fails `validate-review` and you need the exact shape |

## Step 1: init (both modes)

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/skills/tiered-loop/scripts/loopctl.py" init build-1 --goal "Add label support to the parser"
```

Pick a short run id. `init` creates the run directory, a `criteria.json` skeleton, the first ledger line, `.loop/ACTIVE`, and `status.json`. Re-running `init` on an existing run is a mistake, so check `status` first if you resume.

## Step 2: write the criteria first (both modes)

Write `.loop/<run_id>/criteria.json` before any worker starts. Criteria are the yardstick for the reviewer and the auditor. If they are written after the work, they drift toward whatever was built.

- Each criterion is one testable statement with a `severity` (`blocker`, `major` or `minor`) and a `verify` shell command. Exit 0 means pass. Use `null` when only a reviewer can judge it. Verify commands already run from the project root, so write relative paths and never `cd /absolute/path`: that would tie the criteria to one machine. Prefer dense checks (every letter, every boundary, many inputs) over a few sample points, because a planted bug often hides between the samples.
- Split the goal into `tracks`. A track is an independent slice of work with its own criteria. Use `depends_on` only when a track really needs another one finished first.
- Set `budgets` and `tiers`. The defaults that work well are `max_iterations` 3, `max_rounds` 3, `max_agent_calls` 60, `max_seconds` 7200, `stall_rounds` 2. Tiers are `orchestrator` opus (the main session's model, recorded for the token report), `runner` sonnet, `reviewer` sonnet, `worker` haiku, `auditor` sonnet.
- Write `plan.md` next to it: the goal, the tracks, and the order in which they run.

Schema is in `references/criteria.schema.json`. `init` and `verify` validate the file structurally and fail closed (exit 1), so the skeleton from `init` fails until you add tracks and criteria. A minimal criterion looks like this:

```json
{"id": "C3", "track": "T1", "text": "a label with spaces round-trips through the parser", "severity": "blocker", "verify": "python3 -m unittest tests.test_parser.LabelTests"}
```

## Step 7: close the run and report (both modes; in lite mode no audit is required)

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/skills/tiered-loop/scripts/loopctl.py" tree
python3 "${CLAUDE_PLUGIN_ROOT}/skills/tiered-loop/scripts/loopctl.py" tokens --session-transcript /absolute/path/to/session.jsonl
python3 "${CLAUDE_PLUGIN_ROOT}/skills/tiered-loop/scripts/loopctl.py" close
```

`tree` shows which agent did what. `tokens` gives a per-model table (opus, sonnet, haiku), and `--session-transcript` adds your own row. `close` never requires an audit or a review: it writes the final status, removes `.loop/ACTIVE`, and ends the run. Use `close --keep-active` only if you intend to resume the same run.

End the turn with the result: what passed, the audit's `not_checked` list, budget used, and the token split. Do not end on a question unless you are actually blocked.

## Escalation

Stop and ask the user only for a real blocker: a credential you do not have, a decision only the user can make, a command only the user can run, or an exhausted budget (`budget` exit 2, or `stall` STOP) with blocker criteria still failing. For anything else, keep the loop going. Say which blocker it is, what you tried, and what you need, so the user can act in one step.

## Checklist before you say the run is done

Lite mode: `verify` on the whole run exits 0, no criterion is grep-only for behaviour, `close` has run. The rest of this list is for full mode.
