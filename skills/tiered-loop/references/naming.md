# Naming: labels are the visible names

The Agent tool's `description` is what the user sees in the agent tree. The tree shows the name, and falls back to the description, then the type. So the `description` is the label, verbatim. Every label is unique within a run, and it is the same string that the tools use in file names and the ledger.

## Formats

| Label | Used for | Example |
|---|---|---|
| `run#<n>` | runner, n-th runner launch of the run (one per round, plus relaunches) | `run#1` |
| `rev·<lane>#<round>` | reviewer of a lane in a round | `rev·T1#1` (lane = one track), `rev·core#1` (lane = several tracks) |
| `rev#<round>` | the one reviewer that owns the whole run | `rev#1` |
| `work·<track>#<round>.1` | first worker of a track in that round | `work·T1#1.1` |
| `fix·<track>#<round>.<k>` | worker attempt `k` (k 2 or more) | `fix·T1#1.2` |
| `audit#<n>` | auditor, n-th audit of the run | `audit#1` |

Rules:

- The separator in `rev·`, `work·` and `fix·` is the middle dot `·` (U+00B7). It is not a hyphen and not a colon.
- `<track>` is the track id from `criteria.json`, such as `T1`. `<round>` starts at 1. `<k>` starts at 1 for the first worker.
- `<lane>` is the track id when the reviewer owns exactly one track. Otherwise it is a short lane name, such as `core`. Default: one reviewer owns the whole run, label `rev#<round>`, and it spawns one worker per track in parallel where tracks are independent. Several lanes only for many tracks, very different domains, or too much review load.
- A worker label always names its track, never its lane: `work·T2#1.1` belongs to lane `core` in `rev·core#1`.
- Never reuse a label. A fresh worker always gets the next `k`. Never resume a worker.
- Only the `<n>` of `audit#<n>` counts audits, so the second audit is `audit#2`.

## Files that follow the labels

- `briefs/<label>.md` and `reports/<label>.md` use the worker's label, such as `briefs/fix·T1#1.2.md`.
- `review-<track>-<round>-<k>.json` uses the track, round and attempt, with plain ASCII hyphens, such as `review-T1-1-2.json`.
- `audit-<n>.md` and `audit-<n>.json` use the audit number.
- `review-<track>-<round>-<k>.json` is written per track, even when a lane owns several tracks. The lane appears in the reviewer label and in the ledger `label`, not in the file name.

## Checking a label

Before you launch, confirm the description matches the format above, and that no earlier agent in the run already used it. `loopctl tree` lists the labels of the run so far.
