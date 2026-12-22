# Acceptance: Brief 4 (restore drill)

The checklist of [PLAN.md](../PLAN.md) section 10, with the way to check each item. Every box
is unchecked until the owner has seen the check pass; a box is ticked in a pull request
that links the run or the output, never before. (The older [acceptance.md](acceptance.md)
is Brief 2's record.)

Conventions for the commands: bash in WSL, from `/mnt/c/pokusy/project44`. `$BACKUP_BUCKET`,
`$TF_STATE_BUCKET` and `$NODE_ROLE_ARN` are set in the owner's shell only; their values contain
the account ID and are never committed or pasted into a pull request. An error message of the
AWS CLI can hold them too: mask it before you paste it anywhere. "As `claude-ro`" means
the read-only `default` profile.

## From the brief

- [x] **Three `restore-db` runs with RTO and RPO in `results/`; one has `fresh_node: true`.**
  - Seen 2026-12-21: runs 1, 2 and 5 pass (RPO 4, 255 and 7 s; RTO 7, 9 and 445 s), run 5
    with `fresh_node: true` and `instance_changed: true`; runs 3 and 4 fail as described.
  - File: `results/<UTC time>-restore-db-run{1,2,3,4,5}.json`, evidence in `results/evidence/<run>/`.
  - Check: `jq '{run, fresh_node, instance_changed, rpo_seconds, rto_seconds, verdict}' results/*-restore-db-run*.json`
    shows runs 1, 2 and 5 with `verdict: pass` and `rpo_seconds` above 0, and run 5 with
    `fresh_node: true` and `instance_changed: true`. Runs 3 and 4, fresh-node runs before
    the fix was merged, failed before anything was changed (the node's bootstrap had not
    installed the backup timer yet); their records stay as the finding, and run 5 repeats it
    after the fix (see
    [drills/restore-db/README.md](../drills/restore-db/README.md)).
  - Check: `python3 tools/results_table.py --check` and the README table in "Disaster
    recovery" shows these numbers instead of `not measured yet`.

- [x] **`silent-stop` has two records with the rule, both detected.** Seen 2026-12-18:
  973 s and 976 s from the last success, both `pass`; `poll-firing` shows only
  `BackupTooOld` and the always-firing `Watchdog`. (Changed from "one
  `detected: false` and one `detected: true`": the rule was merged before any run and the
  owner chose to keep it, PLAN.md risk 19. The run without the rule is not made; the README
  says so.)
  - File: `results/<UTC time>-silent-stop-run{1,2}.json`.
  - Check: `jq '{run, rule_present, detected, detection_seconds_from_last_success, verdict}' results/*-silent-stop-run*.json`
    shows both runs with `rule_present: true`, `detected: true`, `verdict: pass`, and
    `detection_seconds_from_last_success` between 960 and 1020.
  - Check: in each run's `results/evidence/<run>/poll-firing.jsonl` no alert other than
    `BackupTooOld` becomes active.

- [x] **`BackupTooOld` in `deploy/alerts/rules.yaml`, `runbooks/restore-db.md` and
  `runbooks/backup-too-old.md` are in `main`.** Seen 2026-12-22: all three files and one
  `BackupTooOld` rule are in `main` at 5996cbb; the `monitoring` workflow is green on `main`
  (run 50804206308 at 9b9e243, and `deploy/alerts`, `deploy/monitoring`, `runbooks` and
  `tests/alerts` have not changed since).
  - Check: `git fetch origin && for f in deploy/alerts/rules.yaml runbooks/restore-db.md runbooks/backup-too-old.md; do git cat-file -e "origin/main:$f" && echo "ok $f"; done`
    and `git show origin/main:deploy/alerts/rules.yaml | grep -c 'alert: BackupTooOld'` prints 1.
  - Check: the `monitoring` workflow is green on `main` (it requires every `runbook_url` in
    `deploy/alerts/` to point to an existing runbook and runs the promtool tests).

- [ ] **No current object in the bucket is older than 7 days (plus S3's delay, with 24 h
  allowed for it), and `backup-audit.yml` checks the same.**
  - So far (2026-12-22): the oldest of 140 objects is 4 days old (2026-12-18 14:07 UTC), and
    the audit is green (run 50307458318 by hand on 2026-12-18, run 50805937384 on schedule on
    2026-12-21). That does not show the lifecycle at work: nothing was old enough to expire.
  - S3 rounds the 7 days up to the next midnight UTC, so the first dumps expire on 2026-12-26
    at 00:00. It removes them some time after that and documents no upper limit, so an audit
    that fails only on the age can mean that S3 is late: look again before changing anything.
  - To close it: the scheduled audit of Monday 2026-12-28 is green, or the check below, made
    that day, lists times from 2026-12-21 (those expire on 2026-12-29) and none from 2026-12-18.
  - Check (as `claude-ro`, prints times only):
    `aws s3api list-objects-v2 --bucket "$BACKUP_BUCKET" --prefix postgres/ --query 'Contents[].LastModified' --output text`
    shows nothing older than 8 days.
  - Check: `gh workflow run backup-audit.yml` (owner), then `gh run list --workflow backup-audit.yml --limit 3`
    shows a green run; its log is only pass lines.

- [x] **No database password in git, the state, or workflow logs.** Seen 2026-12-22 for git,
  the history and the logs, and on the same day by the owner for both states.
  - Git: `git log -p --all -S POSTGRES_PASSWORD -- . ':!PLAN.md' ':!*.md'` shows only
    references, never a value: `secretKeyRef`, `--from-file` from a temporary file, the CI
    test that reads its own kind Secret, and the gitleaks rule. Seen.
  - History: `gitleaks git --config .gitleaks.toml --redact --no-banner .` (WSL) reports no leaks, and the
    `secrets-scan` workflow is green on `main`. Seen: 41 commits, no leaks; green at 5996cbb.
  - State (owner, as the admin profile, with the node off). Each of the two commands prints
    exactly two lines, `1 check_results` and `1 terraform_version`. These are the last key of
    a state and one of the first, so they show that the whole state was read; any other line
    is a finding:

    ```bash
    names='terraform_version|check_results|password|postgres-auth'
    aws s3 cp "s3://${TF_STATE_BUCKET:?}/infra/terraform.tfstate" - | grep -oiE "$names" | sort | uniq -c
    grep -oiE "$names" infra/bootstrap/terraform.tfstate | sort | uniq -c
    ```

    Seen: both states printed exactly these two lines. No node was running; the last session
    run before the check was the `stop` of 2026-12-21 (run 50831057726).

    While a node runs, the state can also hold the text of `user_data`, which names the Secret
    but holds no value: the node generates the password.
  - Logs: `grep -rniE 'kubeconfig|k3s\.yaml' .github/workflows` finds only `gitops.yml`: the
    check that forbids the k3s config in the node scripts, and the kubeconfig of the job's own
    kind cluster. `gitops.yml` and `app.yml` never print the Secret of their kind cluster:
    the logs of runs 50804206377 and 51091075667 hold no value in the form of that password
    (44 characters of base64). Seen.

## Additional checks

- [x] **`restore` run twice: same checksum, exit 0 both times.** Seen 2026-12-18: after
  run 2, the owner ran the SSM step `restore` again with run 2's `disaster_at` as `Before`
  (status `Success`); `restored` showed the same `checksum_after` as run 2, and a
  `pre_restore` record with the first key under `postgres/pre-restore/` (runs 1 and 2 had
  nothing to save, because `inject` had dropped the database). That second restore was run by
  hand, so it has no record in `results/`; its object `app-20261218T145013Z` was in the
  bucket on 2026-12-22.
  - File: the `restore-db` run's `notes` and the `backup` evidence in `results/evidence/<run>/`.
  - Check: the second `restore` on the warm node shows the same `checksum_after`, and the
    section `run-log` of the `backup` profile has a `pre_restore` record with a key under
    `postgres/pre-restore/` (its section `objects` lists only `postgres/app/`).

- [x] **`iam simulate-principal-policy` for `project44-node`: `s3:DeleteObject` denied,
  `s3:PutObject` outside `postgres/` denied, nothing on the state bucket.** Seen 2026-12-22,
  as `claude-ro`:

  | Resource | Put, get | Delete (object, version) |
  |---|---|---|
  | `postgres/app/x` and `postgres/pre-restore/x` in the backup bucket | allowed | explicit deny |
  | `other/x` in the backup bucket | implicit deny | explicit deny |
  | the state object in the state bucket | implicit deny | implicit deny |

  - Check (as `claude-ro`), one resource per call:

    ```bash
    aws s3api head-bucket --bucket "${TF_STATE_BUCKET:?}" > /dev/null && echo "the state bucket exists"
    for r in "${BACKUP_BUCKET:?}/postgres/app/x" "$BACKUP_BUCKET/postgres/pre-restore/x" \
             "$BACKUP_BUCKET/other/x" "$TF_STATE_BUCKET/infra/terraform.tfstate"; do
      echo "== ${r#*/}"
      aws iam simulate-principal-policy --policy-source-arn "${NODE_ROLE_ARN:?}" \
        --context-entries ContextKeyName=aws:RequestedRegion,ContextKeyValues=eu-north-1,ContextKeyType=string \
        --action-names s3:PutObject s3:GetObject s3:DeleteObject s3:DeleteObjectVersion \
        --resource-arns "arn:aws:s3:::$r" \
        --query 'EvaluationResults[].[EvalActionName,EvalDecision]' --output text
    done
    ```

    The first line matters: the simulator answers `implicitDeny` for a misspelled bucket too.
    Without the region it answers `explicitDeny` to everything, the allowed upload included,
    because it also applies the account's service control policy, which allows only
    `eu-north-1`. Such an answer says nothing about the node's role.
  - Also: `aws iam get-role-policy --role-name project44-node --policy-name backup-objects`
    has no `Delete` allow.

- [x] **`terraform test` in `infra/bootstrap` passes.** Seen: `12 passed, 0 failed` in the
  job `validate` of the `infra` workflow on `main` (run 50150493638 at be91088, 2026-12-17);
  `infra/` has not changed since.
  - Check (WSL): `terraform -chdir=infra/bootstrap init -backend=false && terraform -chdir=infra/bootstrap test`
    reports every run as pass. The `infra` workflow runs the same tests in its job
    `validate` on every pull request that changes `infra/`.

- [x] **After `session.py stop` the backups are still there and the next start restores them
  (run 5, the fresh-node run after the fix).**
  - File: the run 5 record: `fresh_node: true`, `instance_changed: true`, `verdict: pass`,
    `backup_key` older than the new node's boot.
  - Check: the `backup` evidence taken after the new session started lists the keys of the
    session before.
  - Seen 2026-12-21: run 5 restored `app-20261221T144553Z` (taken on the old node) on the
    new node, checksum matched, `pass`.

- [x] **`BackupTooOld` stays inactive on a healthy node for a whole session, including the
  first 20 minutes after boot.** Seen: 2026-12-18 at 22 and 90 minutes after boot, and
  2026-12-21 about 20 minutes after run 5's new node booted, before the stop; only
  `Watchdog` was active each time.
  - File: `tests/alerts/alerts.test.yaml`, the `BackupTooOld` cases (promtool: does not fire
    on a fresh node before the first backup), run by the `monitoring` workflow.
  - Check (owner, live): `python3 tools/drill.py evidence alerts` at the start of a session,
    after 25 minutes and before `session.py stop` shows no `BackupTooOld`.

## Phase checkpoints still to confirm

- [x] `backup-audit.yml` green on a manual run (Phase 8): run 50307458318 on 2026-12-18,
  16 pass lines, nothing else in the log.
- [x] The security agent has been run on the whole tree and the GitHub settings (Phase 8):
  2026-12-18 after the bootstrap, verdict PASS.
- [ ] The understanding check ([understanding-check.md](understanding-check.md)) has been
  done by the owner.
- [x] Owner decision recorded: when to empty and delete the backup bucket. Decided 2026-12-22:
  when Brief 5 is done, and by **2027-04-30** at the latest. The Free plan ends 2027-05-09 at
  the latest, so nine days are left if something goes wrong.
  - Only the owner can do it: the bucket policy denies deletes to everyone else.
  - Before that, turn off the weekly audit (`gh workflow disable backup-audit`): without the
    bucket it fails every Monday.
  - After that, start no more sessions: anyone can claim the name of a deleted bucket, and the
    node would send its dumps there.
