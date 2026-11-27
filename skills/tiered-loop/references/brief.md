# Brief template

The reviewer writes a brief to `.loop/<run_id>/briefs/<label>.md`, then runs `loopctl brief-check` on it. Keep it at 30 lines or fewer, with these four headings exactly.

```markdown
# <label>

## Goal
One or two sentences: what this attempt achieves, and its track.
For a fix attempt, list the findings by stable id (F-T1-001) with their evidence.

## Artefacts
- Create or change: <repo-relative paths>
- Read only: <repo-relative paths>
- Must not touch: <paths outside this track>
- Criteria: <C1, C2> in `.loop/<run_id>/criteria.json`; plan section "<name>" in `.loop/<run_id>/plan.md`

## Done when
- <observable condition, checkable by running or looking>
- Verify: `<exact command from criteria.json>` exits 0

## Report
Write `.loop/<run_id>/reports/<label>.md`: changes, commands run, doubts.
Do not return while a job you started is running. Reply in 5 lines or fewer.
```

Reviewer notes: name exact paths, not areas. Every `Done when` item must be checkable afterwards, because the reviewer checks the real artefact, not the report. A fresh worker has no memory of earlier attempts, so put the findings in the brief.
