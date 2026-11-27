# tiered-loop protocol

Reference for the orchestrator. Read once before `init`.

## Modes

- **lite (default)**: orchestrator writes criteria and briefs, launches `loop-worker` agents directly (haiku by default, sonnet for non-trivial code), and gates with `loopctl verify`. No runner, reviewer or audit; `close` works once verify passes. `status` shows no reviews and no audits, and that is normal.
- **full (opt-in)**: `init --mode full`, or the flags `--review` (reviewer lanes) and `--audit` (blind audit). Use when the user asks or the stakes are high. Everything below about runners, reviewers, audits, rounds and validate-review describes full mode and is unchanged.

`loopctl` never requires an audit or a review for `close`; the mode is recorded in the `init` ledger event and shown by `status`. `init` and `verify` print a WARNING (never a failure) for each criterion whose `verify` is grep-only (grep, rg, test, ls, cat, wc, head, tail, stat only).

## Roles and tiers

| Role (full mode, except Worker and Orchestrator) | Agent type | Default model | Writes | Does |
|---|---|---|---|---|
| Orchestrator | the main session | the session's model (opus recommended) | `.loop/` run state, plus trivial edits by its own judgment (logged as `direct`) | plans, writes criteria and lanes, launches one runner per round, decides at each checkpoint, may overrule, closes |
| Runner (one per round) | `tiered-loop:loop-runner` | sonnet | nothing (no Write/Edit tools; loopctl writes its own state) | launches the reviewer lanes in dependency order, reads `status`/`stall`, runs `verify`, launches and validates the blind audit, returns `CHECKPOINT: AUDIT_PERFECT`, `AUDIT_FAIL` or `ESCALATE <reason>` |
| Reviewer (one per lane) | `tiered-loop:loop-reviewer` | sonnet | only `briefs/`, `reports/`, `regression/` and `review-*.json` in `.loop/<run_id>/` | owns a lane (one or more tracks; by default one reviewer for the whole run). Per track: writes briefs, spawns workers, checks the real artefacts, runs verify, writes that track's review JSON |
| Worker | `tiered-loop:loop-worker` | haiku | project files named in its brief, and its report | does the work from the brief, returns at most 5 lines |
| Auditor | `tiered-loop:loop-auditor` (`model="opus"` when high-stakes) | sonnet or opus | only `audit-<n>.md` and `audit-<n>.json` | fresh-context check of the criteria against the artefacts |

Agent depth: main (0) → runner (1) → reviewer (2) → worker (3), and main → runner → auditor (2). Claude Code refuses a spawn once the spawning agent's depth reaches `CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH` (default 3, served per account; settable in `settings.json` `env`). A refusal makes the runner return `ESCALATE depth_cap`, and the orchestrator falls back to flat mode (it follows `agents/loop-runner.md` itself).

Wait rule: in interactive sessions the harness may run a nested agent in the background even with `run_in_background: false` (fork-subagent mode forces async launches). A runner or reviewer whose child went async ends its turn with no hand-back, is woken by each child's report, and hands back only when every child has finished. Handing back early sends an interim result up the chain.

Tier override: pass the Agent tool's `model` parameter, or pick the `-opus` auditor. Overrides are for hard work only, and the reason belongs in `plan.md`.

The auditor reads only `criteria.json` and the artefacts. It never reads review files, briefs, or reports, so it judges the result and not the story about it.

## Run state layout

```
.loop/
  ACTIVE                      run id of the open run (exists while a run is open)
  <run_id>/
    plan.md
    criteria.json
    ledger.jsonl              append-only, one JSON object per line
    status.json               written by init, status and close
    briefs/<label>.md
    reports/<label>.md
    review-<track>-<round>-<k>.json
    audit-<n>.md
    audit-<n>.json
    regression/<finding-id>.sh
```

`ledger.jsonl` events the tools write: `init`, `spawn`, `agent_stop`, `direct`, `verify`, `review`, `audit`, `regression`, `overrule`, `note`, `close`. Every line has `ts`, `run_id` and `event`. Writes are a single append under a file lock.

## Round and attempt semantics

- **round**: orchestrator-level. Round 1 is the first pass of a track. Each fix round after a failed audit adds 1, and each round gets a fresh runner `run#<n>`. `max_rounds` counts distinct audits, one per audit number.
- **lane**: the set of tracks one reviewer owns. Default is one lane for the whole run, so one reviewer (`rev#<round>`). Split into several lanes (`rev·<lane>#<round>`, for example `rev·core#1`) only for many tracks, very different domains, or a review load too big for one context. Lanes exist so the reviewer's context stays small; a single reviewer also sees cross-track consistency, which separate reviewers miss.
- **attempt** (`k`): worker attempt for one track inside a reviewer. Attempt 1 is the first brief for that track in the round. A new attempt means a fresh worker, never a resumed one. `max_iterations` caps attempts per track in each round.
- **Labels**: `rev#<round>` for a reviewer that owns the whole run, `rev·<lane>#<round>` for a named lane, `work·<track>#<round>.1` for the first worker of a track, `fix·<track>#<round>.<k>` for later workers, `audit#<n>` for audits. See `naming.md`.
- **Finding ids** are `F-<track>-NNN` and stay stable across attempts. The same bug is always the same id, so stall and regression checks can follow it.

## Verdicts

- Review verdict: `PERFECT` (every criterion passes, zero findings, every artefact exists and is fresh, every verify and regression script exits 0), `FIX` (findings remain, attempts left), or `BLOCKED` (the reviewer cannot proceed without a decision).
- Audit verdict: `PERFECT` or `FAIL`.
- `validate-review` enforces the PERFECT rule and vetoes a PERFECT whose verify fails.
- Freshness: an artefact is fresh when its mtime is newer than the brief's mtime. A worker that did not touch the artefact produces a stale one, and that is a failure.

## validate-review rules

`validate-review` is fail-closed. It exits 1 and rejects the file when any of these hold. The shape is `references/review.schema.json` (review or audit variant).

- The file is not valid JSON, or is not an object.
- A key is not allowed (no extra keys at any level), a required key is missing, or a value has the wrong type.
- `evidence` and other required strings are empty.
- `round`, `attempt` and `audit` are integers of 1 or more.
- A finding id does not match `F-<track>-NNN` (three digits), and a criterion id does not match `C<n>`.
- A criterion or finding names a criterion that is not in `criteria.json`. A review must carry every criterion of its track; an audit carries every criterion.
- An artefact does not exist on disk.
- A `regressions_added` entry is not an existing `regression/<id>.sh` file.
- Verdict `PERFECT` requires every criterion passing, zero findings, and every artefact existing and fresh. A PERFECT whose verify commands fail is vetoed.
- Verdict `FIX` (review) or `FAIL` (audit) needs at least one finding or one failing criterion.
- Review verdicts are `PERFECT`, `FIX` or `BLOCKED`. Audit verdicts are `PERFECT` or `FAIL`.

## Exit codes

- `0`: ok.
- `1`: a check failed (verify, validate-review, brief-check, stall RETHINK).
- `2`: budget exhausted, stall STOP, or a usage error.

## Budgets

`criteria.json` carries `budgets`:

- `max_iterations`: worker attempts per track in each round (a fresh worker each time).
- `max_rounds`: distinct audits. Validating the same audit again does not count twice.
- `max_agent_calls`: agent calls, counted from `agent_stop` events (falls back to `spawn`).
- `max_seconds`: elapsed time since `init`.
- `stall_rounds`: consecutive attempts without more passing criteria before RETHINK. One more attempt after that is STOP. It is not a budget, and `budget` does not count it.

`loopctl budget` reports and enforces the first four limits. It exits 2 as soon as one is spent.

## Hooks that enforce the run

- `PreToolUse` on Write, Edit, MultiEdit and NotebookEdit, all inside `.loop/<run_id>/`:
  - reviewer: only `briefs/`, `reports/`, `regression/` and `review-*.json`;
  - auditor: only `audit-*.md` and `audit-*.json`;
  - runner: every Write/Edit is denied (it has no such tools; the guard is the backstop);
  - all three: `criteria.json`, `plan.md`, `ledger.jsonl`, `status.json` and `ACTIVE` are denied.
  
  The run root is found from the target path first, then from the session cwd, so a run in another project than the session's cwd still works.
  
  The main session is never blocked: it judges what is trivial enough to do itself, with no fixed line limit. While a run is active, each of its edits outside `.loop/` is logged as a `direct` ledger event {path, tool, lines}. `TIERED_LOOP_GUARD=off` disables the guard.
- `SubagentStop`: appends an `agent_stop` line with label, type, model, depth, parent, token counts and seconds, for `tree` and `tokens`.
- `SessionStart` on resume or compact: prints a short status when a run is active.

Known hole: Bash can still write files. Nothing guards Bash writes, so the rules above are only as strong as the orchestrator's discipline.

## Commands by phase

- Start: `init`
- Criteria: you write `criteria.json` by hand against `criteria.schema.json`. `init` and `verify` then validate it structurally and fail closed.
- Work: `brief-check`, `verify`, `validate-review`, `regress add`, `ledger`
- Progress: `status`, `budget`, `stall`, `tree`
- Audit: `verify`, `validate-review` on `audit-<n>.json`
- Finish: `tokens`, `close`, `close --keep-active`
