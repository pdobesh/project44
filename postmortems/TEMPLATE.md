# Postmortem NNNN: <drill> — <one line on what happened>

Copy this file to `postmortems/NNNN-<drill>.md` after the drill's runs (PLAN.md,
Phase 7). Blameless: describe what the system and the people saw and did, not who was at
fault. Everything here is public: times and numbers from `results/`, no account IDs, ARNs,
IPs or Secret contents.

- Drill: `<disk-full | oom-kill | bad-release>` ([README](../drills/<drill>/README.md))
- Runs: `results/<run>.json`, ... (evidence in `results/evidence/<run>/`)
- Runbook followed: [`runbooks/<alert>.md`](../runbooks/<alert>.md)
- Date (UTC): YYYY-MM-DD
- Author: <GitHub handle>

## Summary

Three or four sentences: the fault that was injected, what alerted and how fast, what
mitigated it, and whether the cluster came back healthy.

## Hypothesis against result

From `drills/<drill>/expected.json` and the README table (seconds, median and range over
the runs):

| Interval | Expected | Max | Result (median, min–max, n) | Within max |
|---|---|---|---|---|
| injected → alert firing | | | | |
| firing → mitigated | — | — | | — |
| mitigated → alert resolved | | | | |

Other alerts that fired during the runs, and whether they were expected (PLAN.md, Risks:
chart rules may fire during drills):

## Timeline (UTC, one run)

From the run's evidence; `pending` and `firing` are Prometheus' times, not the tool's.

| Time | Event | Source |
|---|---|---|
| hh:mm:ss | inject started | `03-inject.jsonl` |
| hh:mm:ss | fault in place (`injected`) | |
| hh:mm:ss | `<Alert>` pending | `poll-firing.jsonl` |
| hh:mm:ss | `<Alert>` firing | pending + 1 min |
| hh:mm:ss | runbook opened, first diagnosis step | owner's notes |
| hh:mm:ss | mitigated | `cleanup` |
| hh:mm:ss | `<Alert>` resolved | `after-alerts` history |
| hh:mm:ss | `verify`: healthy, no leftovers | `verify` |

## Detection

Did the alert fire for the right reason, with a summary and description that pointed at
the fault? Anything that fired too early, too late, or not at all? Any false alert in the
quiet minutes before the inject?

## Diagnosis with the runbook

Follow the runbook by hand, as if the cause were unknown. For each step: did it work as
written, was the output what the runbook said to expect, what was unclear or missing?

## Mitigation and recovery

What stopped the impact, and how long until the alert resolved and `verify` reported a
healthy cluster. Anything left behind that `cleanup` or `health` did not catch?

## What went well

-

## What went wrong or was surprising

-

## Action items

| Action | Type (runbook, alert, drill, tool, docs) | Pull request |
|---|---|---|
| | | |
