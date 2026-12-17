# Understanding check: Brief 4

For the owner, at the end of the brief (PLAN.md section 11): aloud, in English, no notes.
The answers are deliberately not written here. Each question has one line on what a good
answer contains, to check yourself afterwards. Answer from your own runs in `results/`
and from the [README](../README.md) section "Disaster recovery", not from memory of this file.

1. **Define RTO and RPO. Who sets the targets in a company?**
   - A good answer: RTO is how long the service may be down, RPO is how much recent data
     may be lost, measured in time; says how they are measured in this repository
     (D15: from the dump's start time and until the restored checksum is served); the
     business sets them, from the cost of downtime and of lost data, and engineering says
     what they cost and whether they are met.

2. **Why is replication not a backup?**
   - A good answer: a replica copies a `DROP DATABASE`, a bad deploy or corruption within
     seconds; it protects availability, not the history; a backup is a separate, older copy
     that is kept and can be tested; it names the drill's own disaster as the example.

3. **What did the `silent-stop` runs teach you about your alerts?**
   - A good answer: quotes a run's alert polls before `BackupTooOld` fired (nothing else
     reacted) and its detection time against the 960 to 1020 s window; a job that stops
     silently produces no failure to alert on, only an absence of success, so the rule must
     measure the age of the last success and the absence of the metric; what the owner would
     have noticed without the rule; and why the planned run without the rule was not made.

4. **Why does the backup run on the node and not in a pod?**
   - A good answer: pods cannot reach the node's credentials (hop limit 1) and should not;
     giving a pod AWS access without Pod Identity means hop limit 2 or static keys in the
     cluster; the node already has the instance profile, and `kubectl exec` takes the dump;
     what that costs (one node, the alert on the same node) and what production would use
     instead.

5. **What would change with a 1-hour RPO target, and with a 1-minute target?**
   - A good answer: an hour allows a dump every hour (less load, fewer objects, a looser
     lifecycle), and the restore choice stays "a dump before the damage"; a minute leaves
     almost no room between dumps (compare with the dump duration in your records), so it
     points to WAL archiving or a managed database with point-in-time recovery, which costs
     more and has to be tested too; the RTO and the cost are part of the answer.
