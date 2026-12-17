# Runbooks

One runbook per alert in [`deploy/alerts/rules.yaml`](../deploy/alerts/rules.yaml). Every
alert's `runbook_url` points here, and the `monitoring` workflow fails if a runbook is
missing.

| Alert | Severity | Runbook |
|---|---|---|
| `AppHighErrorRate` | critical | [app-high-error-rate.md](app-high-error-rate.md) |
| `AppPodRestarting` | warning | [app-pod-restarting.md](app-pod-restarting.md) |
| `BackupTooOld` | warning | [backup-too-old.md](backup-too-old.md) |
| `DrillFilesystemAlmostFull` | warning | [drill-filesystem-almost-full.md](drill-filesystem-almost-full.md) |
| `TargetDown` | warning | [target-down.md](target-down.md) |

## Getting to the cluster

Nothing in the cluster is exposed: the node has no inbound rule. Everything below runs
in a Session Manager shell on the node, opened from the owner's WSL:

```bash
id=$(aws ec2 describe-instances --region eu-north-1 \
  --filters Name=tag:Project,Values=project44 Name=instance-state-name,Values=running \
  --query 'Reservations[].Instances[].InstanceId' --output text)
aws ssm start-session --region eu-north-1 --target "$id"
```

On the node, `kubectl` is `sudo k3s kubectl`. The examples use:

```bash
alias k='sudo k3s kubectl'
prom() { k get --raw "/api/v1/namespaces/monitoring/services/http:kps-prometheus:9090/proxy/api/v1/$1"; }
```

`prom alerts` lists active alerts, and `prom 'query?query=<url-encoded PromQL>'` runs a
query. For Grafana or the Prometheus UI, use Session Manager port forwarding to the node
and `k -n monitoring port-forward svc/kps-grafana 3000:80` on it.

## Shape of a runbook

1. **Meaning**: what the alert measures and when it fires.
2. **Impact**: what users or the system notice.
3. **Diagnose**: commands, in order, and what each answer means.
4. **Mitigate**: the smallest safe action first.
5. **Verify**: how to see that it is over (the alert resolves on its own).
6. **Known causes**: including the drill that triggers it on purpose.
