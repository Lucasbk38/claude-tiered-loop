# Audit template

An audit is a fresh-context check of the whole run against `criteria.json`. The auditor is `tiered-loop:loop-auditor` (sonnet), launched with `model="opus"` when the run is hard or high-stakes. Its label is `audit#<n>`, and `<n>` counts audits in the run.

## Prompt the orchestrator gives the auditor

Keep it to this. Do not add the reviewers' summaries, the briefs, or the reports, because the auditor must judge the artefacts and not the story about them.

```
Audit run <run_id>. Repo root: <absolute path>.
Read only: .loop/<run_id>/criteria.json and these artefacts: <list of repo-relative paths>.
Do not read review-*.json, briefs/, reports/, or any previous audit.
Write .loop/<run_id>/audit-<n>.md and .loop/<run_id>/audit-<n>.json, following the audit template.
Reply in 5 lines or fewer: verdict, count of failing criteria, path of the JSON.
```

## Output: `audit-<n>.md`

```markdown
# audit#<n> for <run_id>

## Verdict
PERFECT or FAIL, with one line of reason.

## Criteria
| id | severity | pass | evidence |
|---|---|---|---|
| C1 | blocker | true | what was run or seen |

## Findings
- F-T1-001 (criterion C1, severity major): what is wrong, where, and the fix hint.
(none) when there are no findings.

## Not checked
- What was not covered, and why (for example: no way to run the GUI in this environment).
- Every criterion you could not exercise goes here, not silently into PASS.
```

The `## Not checked` section is required. Write it even when it is short. It is how the user learns the audit's blind spots, so an empty or missing section is a failed audit.

## Output: `audit-<n>.json`

Same `criteria` and `findings` shape as a review, plus `audit`, `verdict` and `not_checked`. It has no `track`, `attempt`, `worker` or `brief` keys. Validate it with `loopctl validate-review`. That command detects an audit JSON by its shape (the `audit` and `not_checked` keys, no `track`), or you can force it with `--audit`. `references/review.schema.json` is the reference for the exact shape.

```json
{
  "run_id": "build-1",
  "audit": 1,
  "criteria": [{"id": "C1", "pass": true, "severity": "blocker", "evidence": "verify exit 0, and the parser accepts a spaced label"}],
  "findings": [],
  "verdict": "PERFECT",
  "not_checked": ["the interactive help screen, no terminal in the audit environment"]
}
```

## What the orchestrator does with the result

- `PERFECT`: the run is complete. Report the `not_checked` list to the user.
- `FAIL`: turn each finding into fix work in a new round for its track, then audit again as `audit#<n+1>`. The auditor may write only `audit-<n>.md` and `audit-<n>.json`. A FAIL needs at least one finding or one failing criterion (see the validate-review rules in `protocol.md`).
