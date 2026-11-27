# Eval: toy-textstats

A headless `claude -p` run of `/tiered-loop` on `eval/toy-textstats/` (copied to a scratch project without `hidden_check.py`). The module has 4 planted defects. D4 (`letter_freq` silently drops `z`) only shows up with a dense check over all 26 letters.

Orchestrator Opus 5.5, plugin agents from this repo. Run id `spec-1`.

## Result

- `hidden_check.py` after the run: D1 PASS, D2 PASS, D3 PASS, D4 PASS (exit 0).
- The orchestrator wrote 8 criteria. C6 is the dense check: it counts `AbZz` and expects `z == 2`.
- One review round: `work·T1#1.1` fixed all 4 defects and added tests, and `rev#1` approved (`review` PERFECT).
- `audit#1` (fresh, blind to the review): PERFECT. Its `validate-review` failed 3 times on its own JSON before it got the shape right. That is fail-closed validation doing its job.
- Budget: 3 of 25 agent calls, 1 of 3 rounds, about 129 s.
- Real nesting: `rev#1` (depth 1) spawned `work·T1#1.1` (depth 2), and `track.py` recorded `parent: rev#1`.

## Agent tree

Live capture, polled every 2 s from the session's subagent files: [agent-tree-live.txt](agent-tree-live.txt). `loopctl tree` after the run:

```
spec-1 (orchestrator)
├── rev#1 (tiered-loop:loop-reviewer, claude-sonnet-5-5)
│   └── work·T1#1.1 (tiered-loop:loop-worker, claude-haiku-5-5)
└── audit#1 (tiered-loop:loop-auditor, claude-sonnet-5-5)
```

## Tokens (`loopctl tokens --session-transcript …`)

| family | calls | output | total (incl. cache reads) |
| --- | --- | --- | --- |
| sonnet (reviewer + auditor) | 2 | 5,731 | 270,296 |
| haiku (worker) | 1 | 5,218 | 84,302 |
| orchestrator (opus) | 14 | 8,505 | 608,851 |

First-turn context: worker 7.4k, auditor 7.5k, reviewer 10.9k tokens. A `general-purpose` subagent starts at 36-47k on the same machine, because it loads every tool schema.

## What the run showed

- After the PERFECT review, the orchestrator made two `direct` edits: a one-line guard for a negative `n`, and an 8-line test. Both are in the ledger and the audit covered them. The new test goes against the skill's own guidance ("needs new tests → delegate"), so it is noted here as a judgment slip.
- The orchestrator wrote `cd <absolute path> &&` at the start of each verify command. That is not needed, because verify already runs at the project root.

Files: [ledger.jsonl](ledger.jsonl), [criteria.json](criteria.json), [audit-1.md](audit-1.md), [audit-1.json](audit-1.json), [tree-and-tokens.txt](tree-and-tokens.txt).
