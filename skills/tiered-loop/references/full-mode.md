# tiered-loop: full mode

Read this only for a full run (`full`, `--review`, `--audit`). Steps 1, 2, 7 and Escalation are in `SKILL.md`.


You write the criteria and the plan, then hand each round to a Sonnet runner (`tiered-loop:loop-runner`), which launches the reviewer lanes and the blind audit and comes back only at a checkpoint. You make every decision that needs judgment: criteria, lanes, fix-or-overrule, rethink, close. You do not do the bulk work or the routine steps yourself.

Why this split: the main session's context is the most expensive one (the conversation, the system prompt, every tool schema), and it is re-read on every turn. The routine turns (launch, wait, `status`, `verify`, launch the audit) go to a runner with a ~10k context. The judgment stays with you because only you have the user's conversation. The reviewer and auditor with fresh context check what the author would otherwise rationalize away. A check you did not run yourself is the only one you can trust, so the checks never come from the worker.

## Step 3 (full): plan the lanes, then hand the round to the runner

**Lanes.** A reviewer owns a lane: one or more tracks. By default there is ONE reviewer for the whole run, labelled `rev#<round>`. Keep one reviewer unless there are many tracks (one reviewer cannot hold them all in context), the tracks are in very different domains that need different checks (for example a parser and a deployment script), or the review load is too big for one context. When you split, give each lane a short name, for example `rev·core#1` and `rev·docs#1`. A dependency alone is not a reason to split: dependent tracks wait inside one lane. One reviewer costs fewer Sonnet calls and sees cross-track consistency (shared names, interfaces, duplicated logic) that separate reviewers would each miss. Write the lanes in `plan.md`.

**The runner.** The round itself is mechanics: launch the lanes in dependency order, wait, read `status` and `stall`, run `verify`, launch the blind audit, validate it. That is most of the turns of a run, and on the main session every turn re-reads your whole context (conversation, system prompt, every tool schema). So you hand the round to `tiered-loop:loop-runner`, a Sonnet agent with a restricted tool list (about 10k tokens of context), and you only come back for the decisions. You keep the user's intent and the judgment; the runner keeps the volume.

```
Agent(subagent_type="tiered-loop:loop-runner", description="run#1", prompt="...")
```

You may launch it in the background so the user can keep talking to you; you are notified when it reaches a checkpoint. The prompt gives:

- the absolute project root, run dir and `criteria.json` path,
- the round, the runner label `run#<n>` (n counts runner launches in the run), and the next audit number,
- the lanes: each reviewer label with its track ids and their criteria ids,
- the goal in one or two sentences, where the artefacts live, and what the lanes must not touch,
- for a fix round: the findings to fix by id with their evidence, and any hint or overrule you decided.

Never send a message to a runner or reviewer that is still running. A message to a running agent moves its current tool call (the child it is waiting on) to the background, so it returns early with nothing verified. If the plan changes mid-round, wait for the runner, or stop it and launch a fresh one.

**Never use `general-purpose` inside a loop.** It starts at 36-47k tokens of context, against 5-11k for the plugin's agents, because a restricted `tools:` list drops all the MCP and tool schemas. Use only `tiered-loop:loop-runner`, `loop-reviewer`, `loop-worker` and `loop-auditor` (pass `model="opus"` for a hard audit). The `description` is the label the user sees in the agent tree; formats are in `references/naming.md`.

**Nesting.** The chain is main → runner → reviewer → worker (and main → runner → auditor), so a worker sits at depth 3. Claude Code caps the depth with `CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH` (default 3, server-side; settable in `settings.json` `env`). In interactive sessions the harness may also run nested agents in the background even with `run_in_background: false`; the runner and reviewer handle that with a wait rule (end the turn, get woken by the child's report, hand back only when every child is done), checked live at depth 3.

## Step 4 (full): decide at each checkpoint

The runner's reply starts with `CHECKPOINT:`. Check the state before acting on it: `status`, `budget`, and the audit JSON when there is one. Then:

- `AUDIT_PERFECT`: read `audit-<n>.md` and its `not_checked` list. If nothing in `not_checked` is a blocker you must still cover, go to Step 7.
- `AUDIT_FAIL`: read `audit-<n>.md`. For each finding, decide: fix it (it goes into the next round's notes), or overrule it (Step 6, with a reason). If a criterion turns out to be wrong rather than the work, fix the criterion, and say so in `plan.md` and with `ledger note reason=...`: changing the yardstick after the fact is exactly what the criteria-first rule guards against, so it needs a written reason. Then launch a fresh runner with `round` + 1, so the labels become `rev#2` and `work·T1#2.1`. Each distinct audit counts as one round against `max_rounds`.
- `ESCALATE tracks`: a track is FIX or BLOCKED after its attempts, or `stall` says STOP. Change the approach before relaunching: narrow the track, split it, rewrite its criteria with a reason, or add a precise hint to the next round's notes. Do not relaunch the same thing.
- `ESCALATE verify`, `ESCALATE audit-invalid`: read the failing output and decide like a failed audit.
- `ESCALATE budget`: stop and escalate to the user (see Escalation).
- `ESCALATE depth_cap`: nesting is capped below 3 here. Switch to flat mode for the rest of the run: you follow the procedure in `${CLAUDE_PLUGIN_ROOT}/agents/loop-runner.md` yourself, launching the reviewers and the auditor directly. Say so in `plan.md`, and tell the user they can set `CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH` to 3 or more in `settings.json` `env`.

Use `validate-review <file>` on any review or audit file you doubt. It is fail-closed: it rejects extra keys, empty evidence, unknown criteria or finding ids, missing regression scripts, and a FIX with nothing to fix (the full rules are in `references/protocol.md`). It also runs `verify` again, so a PERFECT verdict that does not hold is rejected with a VETO.

## Step 5: regressions

When a reviewer finds a real bug, it adds a regression script so that the bug cannot come back silently. You can add one yourself too:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/skills/tiered-loop/scripts/loopctl.py" regress add F-T1-001 --cmd "python3 -m unittest tests.test_parser.LabelTests" --from F-T1-001
```

Every later `verify` runs all `regression/*.sh` scripts, so fixed bugs stay fixed for the rest of the run. Finding ids are stable across attempts (`F-<track>-NNN`): the same bug keeps the same id.

## Step 6: budgets, overrule, and the delegation rule

Check the budget before every launch:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/skills/tiered-loop/scripts/loopctl.py" budget
```

It prints used and maximum values for agent calls, attempts per track (`max_iterations`), rounds (distinct audits) and elapsed seconds, and exits 2 when any is exhausted.

**Overrule** is for the case where you judge a finding wrong, or a criterion unmet but acceptable. Overruling must have a reason and a target, and it is recorded in the ledger so the user can see it:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/skills/tiered-loop/scripts/loopctl.py" ledger overrule reason="verify command needs a fixture the sandbox lacks" target=F-T2-002
```

Use it rarely. An overrule with no real reason is the way a loop quietly stops being a loop.

**Delegation rule.** During an active run, real work goes to reviewer tracks. You may still make trivial edits yourself, so you never spawn an agent for a one-liner: a typo, a value, a rename, a small fix you already fully understand. There is no fixed size limit; you judge. A good test: if the edit needs exploration, reasoning about side effects, or new tests, it is not trivial, so delegate it. The guard never blocks your edits. It appends a `direct` line to the ledger for each one, so `status` and the audit can see them. Subagents are held to their own paths: a reviewer writes only `briefs/`, `reports/`, `regression/` and `review-*.json` under `.loop/<run_id>/`, an auditor only `audit-*.md` and `audit-*.json`, and `criteria.json`, `plan.md`, `ledger.jsonl`, `status.json` and `ACTIVE` are denied to both. Why: your own edit has no reviewer and no fresh worker, so nothing checks it before the audit. Direct edits are still covered by `verify` and the audit.

Do not get around the guard with Bash. The guard only sees Write and Edit, so Bash can still write files. That is a known hole, and it is the reason the rule is stated here as well as enforced. Use `TIERED_LOOP_GUARD=off` only when the user explicitly asks for it.

## Resuming after a compaction

The `SessionStart` hook prints a short status when a run is active. A runner launched in the background keeps going during a compaction; wait for its checkpoint. Then re-read the state before acting: `plan.md`, `criteria.json`, `status.json`, and run `status` and `budget`. Do not trust your memory of the last round.

## Example: a labels feature

Goal: add label support to a small parser. Two tracks, `T1` for the parser and `T2` for the output formatter, where `T2` depends on `T1`.

- `T1` criteria: `C1` the parser accepts `key:value` labels with spaces; `C2` labels with a colon in the value are split only at the first colon, with `verify` running the parser tests.
- `T2` criteria: `C3` the formatter prints labels sorted by key, with a regression script added for any bug found.

Run `init`, write `criteria.json` with those two tracks, and `plan.md` with one lane `rev#1` owning both. Launch `run#1`. The runner launches `rev#1`, which writes the T1 brief, spawns `work·T1#1.1`, waits for T1 to reach PERFECT, then spawns `work·T2#1.1` for T2, and writes `review-T1-1-1.json` and `review-T2-1-1.json`. The runner runs `verify`, launches `audit#1`, validates it, and returns `CHECKPOINT: AUDIT_FAIL` with one finding on T2. You decide it is real, and launch `run#2` with round 2 and that finding in the notes; it returns `AUDIT_PERFECT`, and you close. Your own turns: init, criteria, two launches, two decisions, close.

## Checklist (full mode)


- Every track is PERFECT, and `verify` on the whole run exits 0.
- The audit verdict is PERFECT, and its `not_checked` list is shown to the user.
- Every checkpoint decision (fix round, overrule, criterion change, flat mode) is written in `plan.md` or the ledger.
- Every direct (trivial) edit of yours is in the ledger, and none of them was real work that should have been a track.
- Every overrule has a reason and a target in the ledger.
- `close` has run, and the token table is reported.
