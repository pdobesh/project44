# Acceptance: Brief 4 (restore drill)

The checklist of [PLAN.md](../PLAN.md) section 10, with the way to check each item. Every box
is unchecked until the owner has seen the check pass; a box is ticked in a pull request
that links the run or the output, never before. (The older [acceptance.md](acceptance.md)
is Brief 2's record.)

Conventions for the commands: bash in WSL, from `/mnt/c/pokusy/project44`. `$BACKUP_BUCKET`,
`$TF_STATE_BUCKET` and `$NODE_ROLE_ARN` are set in the owner's shell only; their values contain
the account ID and are never committed or pasted into a pull request. "As `claude-ro`" means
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

- [ ] **`BackupTooOld` in `deploy/alerts/rules.yaml`, `runbooks/restore-db.md` and
  `runbooks/backup-too-old.md` are in `main`.**
  - Check: `git fetch origin && for f in deploy/alerts/rules.yaml runbooks/restore-db.md runbooks/backup-too-old.md; do git cat-file -e "origin/main:$f" && echo "ok $f"; done`
    and `git show origin/main:deploy/alerts/rules.yaml | grep -c 'alert: BackupTooOld'` prints 1.
  - Check: the `monitoring` workflow is green on `main` (it requires every `runbook_url` in
    `deploy/alerts/` to point to an existing runbook and runs the promtool tests).

- [ ] **No current object in the bucket is older than 7 days (plus S3's documented delay of
  up to 24 h), and `backup-audit.yml` checks the same.**
  - Check (as `claude-ro`, prints times only):
    `aws s3api list-objects-v2 --bucket "$BACKUP_BUCKET" --prefix postgres/ --query 'Contents[].LastModified' --output text`
    shows nothing older than 8 days.
  - Check: `gh workflow run backup-audit.yml` (owner), then `gh run list --workflow backup-audit.yml --limit 3`
    shows a green run; its log is only pass lines.

- [ ] **No database password in git, the state, or workflow logs.**
  - Git: `git log -p --all -S POSTGRES_PASSWORD -- . ':!PLAN.md' ':!*.md'` shows only
    `secretKeyRef` references, never a value.
  - History: `gitleaks git --config .gitleaks.toml --redact --no-banner .` (WSL) reports no leaks, and the
    `secrets-scan` workflow is green on `main`.
  - State (owner, as the admin profile): `terraform -chdir=infra show -no-color | grep -ci -e POSTGRES_PASSWORD -e postgres-auth`
    and the same for `infra/bootstrap` print `0`.
  - Logs: `grep -rniE 'kubeconfig|k3s\.yaml' .github/workflows` finds no step that uses a
    kubeconfig, and `gitops.yml` never prints its kind Secret (read the run's log of
    the job once).

## Additional checks

- [x] **`restore` run twice: same checksum, exit 0 both times.** Seen 2026-12-18: after
  run 2, the owner ran the SSM step `restore` again with run 2's `disaster_at` as `Before`
  (status `Success`); `restored` showed the same `checksum_after` as run 2 and a
  `pre_restore` record with a second key under `postgres/pre-restore/`. That second restore
  was run by hand, so it has no record in `results/`.
  - File: the `restore-db` run's `notes` and the `backup` evidence in `results/evidence/<run>/`.
  - Check: the second `restore` on the warm node shows the same `checksum_after`, and the
    `backup` profile lists a second object under `postgres/pre-restore/`.

- [ ] **`iam simulate-principal-policy` for `project44-node`: `s3:DeleteObject` denied,
  `s3:PutObject` outside `postgres/` denied, nothing on the state bucket.**
  - Check (as `claude-ro` if it may run the simulator, otherwise the owner):
    `aws iam simulate-principal-policy --policy-source-arn "$NODE_ROLE_ARN" --action-names s3:DeleteObject s3:PutObject s3:GetObject --resource-arns "arn:aws:s3:::$BACKUP_BUCKET/postgres/app/x" "arn:aws:s3:::$BACKUP_BUCKET/other/x" "arn:aws:s3:::$TF_STATE_BUCKET/x" --query 'EvaluationResults[].[EvalActionName,EvalResourceName,EvalDecision]' --output text`
    (mask the account ID and bucket names before pasting the output anywhere).
  - Also: `aws iam get-role-policy --role-name project44-node --policy-name backup-objects`
    has no `Delete` allow.

- [ ] **`terraform test` in `infra/bootstrap` passes.**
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
- [ ] Owner decision recorded: when to empty and delete the backup bucket (before the
  account closes; the Free plan ends 2027-05-09 at the latest).
