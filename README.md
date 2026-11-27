# tiered-loop

A [Claude Code](https://claude.com/claude-code) plugin that runs a build as a loop of tiers. The main session (Opus) plans and judges. A runner (Sonnet) drives each round and comes back only at decision points. Reviewers (Sonnet) each own a lane of one or more tracks, write a brief per attempt, and check the real files. Fresh Haiku workers do the actual edits. In full mode only, a blind auditor (Sonnet, or Opus on request) checks the result at the end.

The idea is simple: write the acceptance criteria first, let cheap workers do the work, and never trust a "done" message. A review only passes if its checks pass, and a final audit that cannot see the reviews has the last word.

## The loop

```mermaid
flowchart TD
    O[Orchestrator<br/>main session, Opus] -->|writes criteria.json| C[(criteria.json)]
    O -->|one per round| N[Runner<br/>Sonnet]
    N -->|one per lane| R[Reviewer<br/>Sonnet]
    R -->|writes brief| B[(brief)]
    R -->|spawns fresh| W1[Worker<br/>Haiku]
    R -->|spawns fresh| W2[Worker<br/>Haiku]
    W1 -->|report| R
    W2 -->|report| R
    R -->|checks real files, writes review JSON| V{validate-review<br/>+ verify veto}
    V -->|not PERFECT| R
    V -->|PERFECT on every track| A[Blind auditor<br/>Sonnet or Opus]
    N -->|launches| A
    A -->|audit JSON| F{audit passes?}
    F -->|no: checkpoint, fix-or-overrule decision| O
    F -->|yes| D[Done]
```

Workers of independent tracks run in parallel. Dependent tracks wait for their inputs. A reviewer spawns a new worker for each attempt, and never reuses one. Why a runner: the main session's context (conversation, system prompt, every tool schema) is the most expensive one and is re-read on every turn, while most turns of a round are routine (launch, wait, `status`, `verify`, launch the audit). The runner does those with a ~10k context. The judgment (criteria, fix or overrule, rethink, close) stays in the main session, the only place that has the user's conversation.

Nesting is main → runner → reviewer → worker, so workers sit at depth 3. In interactive sessions Claude Code may launch nested agents in the background even with `run_in_background: false`. The runner and reviewers follow a wait rule: when a child goes async they end their turn without handing back, are woken by the child's report, and hand back only when every child is done. Nobody ever messages a running agent: that moves its current child call to the background and it returns early. If spawn depth is capped below 3, the runner reports `ESCALATE depth_cap` and the main session runs the round itself (flat mode).

Never use `general-purpose` inside a loop. Measured first-turn context is about 36-47k tokens for general-purpose versus about 5.4k for tiered-loop:loop-auditor, because a restricted `tools:` list drops all the MCP and tool schemas. Always use the plugin's agents, or another agent whose `tools:` list is restricted.

## Install

```sh
claude plugin marketplace add Lucasbk38/claude-tiered-loop && claude plugin install tiered-loop@claude-tiered-loop
```

Then restart Claude Code, or run `/reload-plugins`.

Tip: nested subagents are limited to 3 levels by default, which is exactly what a run needs (main → runner → reviewer → worker). Raise the limit with `CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH` (for example `5`) in the `env` block of `settings.json`.

For live agent names in the terminal, pair it with [agent-tree](https://github.com/Lucasbk38/claude-agent-tree). Without it the agents still run, but you will not see the parent and child tree.

## Modes

- **lite (default)**: the main session writes criteria (executable verify commands), launches `loop-worker` agents directly (Haiku by default, Sonnet for non-trivial code) and gates with `loopctl verify`. No reviewer, no blind audit; `close` succeeds once verify passes. Measured: reviewer lanes and the audit cost 17-39% of a run without catching real defects on product code.
- **full (opt-in)**: `full`, or flags `--review` (reviewer lanes) / `--audit` (blind audit). Use when you ask for it or the stakes are high. This is the flow described below.

`loopctl init <id> --mode lite|full` records the mode. `init` and `verify` print a WARNING for grep-only criteria: behaviour criteria should be executable.

## Usage

```
/tiered-loop <task>
```

What happens in full mode (lite skips steps 3 to 6: workers run directly and `verify` is the gate):

1. The orchestrator picks a short run id and runs `loopctl init`. This creates the run folder and marks it active.
2. It writes `criteria.json`: a list of testable criteria, each with a shell command that exits 0 when the criterion passes.
3. It launches a runner for the round. The runner starts one reviewer per lane (usually one for the whole run). Each reviewer writes briefs and spawns workers.
4. Each track is checked against its criteria. A track is done when its review is PERFECT and its verify commands pass.
5. When every track is PERFECT, a blind auditor reads only `criteria.json` and the project files, and re-runs the verify commands.
6. The runner returns at a checkpoint. If the audit fails, the orchestrator decides what to fix or overrule and launches a runner for the next round. When the audit passes, the run is closed.

## Run state

Everything lives in `.loop/<run_id>/` in your project. The file `.loop/ACTIVE` holds the id of the open run.

```
.loop/
├── ACTIVE                      # run id while a run is open
└── <run_id>/
    ├── plan.md                 # orchestrator's plan and tier overrides
    ├── criteria.json           # criteria, tracks, tiers, budgets
    ├── ledger.jsonl            # append-only event log
    ├── briefs/<label>.md       # one brief per worker
    ├── reports/<label>.md      # one report per worker
    ├── review-<track>-<round>-<k>.json
    ├── audit-<n>.md / .json
    ├── regression/<id>.sh      # checks that run on every verify
    └── status.json
```

## loopctl

`skills/tiered-loop/scripts/loopctl.py` is the run controller. It uses only the Python 3 standard library.

| Command | What it does |
| --- | --- |
| `init <run_id> --goal TEXT` | Create the run folder, a `criteria.json` skeleton and the first ledger line. Marks the run active. The skeleton has no tracks or criteria yet, so it fails validation until you fill it in. |
| `brief-check <file>` | Reject a brief over 30 lines, an empty brief, or one missing a required heading. |
| `verify [--track T] [--json]` | Validate `criteria.json` structurally (fail closed), then run each criterion's verify command and every `regression/*.sh`. `--track` limits the criteria to one track. Checks run in parallel (duplicates once) and print their timings. Exit 1 if any fails. |
| `validate-review <file> [--audit]` | Fail-closed check of a review or audit JSON (rules below). `--audit` forces the audit form; otherwise the shape decides. A PERFECT verdict is vetoed if its verify commands fail. |
| `regress add <id> --cmd CMD [--from FINDING]` | Write `regression/<id>.sh`, a check that runs on every later verify. `--from` names the finding it guards. |
| `ledger <event> [key=value ...]` | Append one event to the ledger. `overrule` needs `reason=` and `target=`. |
| `budget` | Show agent calls, attempts per track, rounds and seconds used against the limits. Exit 2 if any is spent. |
| `stall --track T` | Report RETHINK, then STOP, when a track stops improving. |
| `status` | Print the run state and write `status.json`. Lists any direct edits. |
| `tree` | Print the run's agents as a tree. |
| `tokens [--session-transcript PATH]` | Token use per model family. |
| `close [--keep-active]` | Close the run and remove `.loop/ACTIVE`. |

Every command accepts `--run <id>`. Without it, the run is the one in `.loop/ACTIVE`.

Exit codes: 0 is ok, 1 is a failed check, 2 is an exhausted budget or a usage error.

`validate-review` rejects anything `references/review.schema.json` forbids: extra keys, empty evidence, ids that do not match (`F-<track>-NNN`, `C<n>`), criteria that are not in `criteria.json`, and `regressions_added` entries that are not existing `regression/*.sh` files. A FIX review or FAIL audit needs at least one finding or one failing criterion. A PERFECT verdict needs every criterion passing, no findings, and fresh artefacts.

## Budgets and stall

Defaults, set in `criteria.json`:

| Limit | Default | Meaning |
| --- | --- | --- |
| `max_iterations` | 3 | Worker attempts per track in each round (a fresh worker each time) |
| `max_rounds` | 3 | Distinct audits. Validating the same audit again does not count twice |
| `max_agent_calls` | 60 | Agent calls in the run |
| `max_seconds` | 7200 | Wall-clock time from `init` |
| `stall_rounds` | 2 | Attempts without progress before RETHINK, then STOP |

`budget` reports and enforces the first four limits and exits 2 as soon as one is spent. `stall_rounds` is not a budget; `stall` uses it.

A track stalls when its count of passing criteria does not increase for `stall_rounds` attempts in a row.

## Tier overrides

The default tiers are in `criteria.json`: orchestrator `opus`, reviewer `sonnet`, worker `haiku`, auditor `sonnet`. To change one agent, pass the Agent tool's `model` parameter (for example `model="opus"` on a reviewer). For a hard run, launch `tiered-loop:loop-auditor` with `model="opus"`. Write the reason for any override in `plan.md`.

## Trivial direct edits

The orchestrator may make trivial edits itself, such as a typo, a value, a rename or a one-line fix it already understands. Real work is always delegated to a track. The guard logs each direct edit outside `.loop/` as a `direct` event in the ledger. `loopctl status` lists them, and `verify` and the audit still cover them.

## Write guard

The guard runs on Write, Edit, MultiEdit and NotebookEdit. It limits what the subagents may write, all inside `.loop/<run_id>/`:

- Reviewer: only `briefs/`, `reports/`, `regression/` and `review-*.json`.
- Auditor: only `audit-*.md` and `audit-*.json`.
- Both: `criteria.json`, `plan.md`, `ledger.jsonl`, `status.json` and `.loop/ACTIVE` are denied.

The main session is not blocked. `TIERED_LOOP_GUARD=off` turns the guard off.

## Known limits

- Bash can still write files. The guard only checks Write, Edit, MultiEdit and NotebookEdit, so a reviewer or auditor could write outside `.loop/` through a shell command.
- Depth-2 workers cannot spawn. A reviewer can spawn workers, but those workers cannot spawn further agents.
- Hooks load at session start. After you install or change the plugin, restart Claude Code or run `/reload-plugins`.
- The SubagentStop hook waits up to about 1.25 s for the transcript to flush. If the flush is slower, that agent's token counts may be missing from the ledger.
- Orchestrator tokens are counted only when you pass `--session-transcript` to `loopctl tokens`.
- Set `TIERED_LOOP_GUARD=off` to turn the write guard off.

## License

MIT. See [LICENSE](LICENSE).
