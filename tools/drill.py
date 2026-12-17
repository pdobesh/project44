#!/usr/bin/env python3
"""Run one drill on the node through SSM and record when its alerts fired.

Usage (the owner, in WSL, with the operator profile from the bootstrap output):
    python3 tools/drill.py run <drill> [--run N]     # disk-full | oom-kill | bad-release
    python3 tools/drill.py evidence <profile> [--pod NAME]   # one evidence profile
    python3 tools/drill.py check-denied              # AWS-RunShellScript must be denied
    python3 tools/drill.py restore-db [--run N] [--fresh-node] [--inject-delay SECONDS]
    python3 tools/drill.py silent-stop [--run N] [--window 30m]

`run`:
 1. evidence cluster and alerts before; stops if an expected alert is already active
 2. drill <drill> inject: t_inject is the `injected` record's timestamp
 3. evidence alerts every 10 s until every expected alert fires (or a timeout)
 4. drill <drill> cleanup (t_mitigated), then verify (health after cleanup)
 5. evidence alerts every 10 s until the expected alerts are gone
 6. evidence alerts (with the 30-minute history) and cluster after
 7. raw outputs in results/raw/<run>/ (gitignored), tools/redact.py copies them to
    results/evidence/<run>/, and results/<run>.json is written from the redacted copies

Alert times come from Prometheus, not from this tool's clock: pending is the alert's
activeAt, firing is activeAt + the rule's 1 minute, resolved is the end of the firing
interval in the ALERTS history (10 s steps).

`restore-db` (Brief 4, PLAN.md D15 and Phase 6): prepare -> (run 2: wait 4 min) -> inject ->
(--fresh-node: session stop and start, wait for postgres-0 and the app) -> restore -> verify
-> cleanup, with the evidence profiles backup and cluster before and after. Writes
results/<UTC yyyymmddTHHMMSSZ>-restore-db-run<N>.json (PLAN.md section 8) from the redacted
evidence only; results/evidence/<same name>/ holds the redacted output. Fields:
    drill, run, fresh_node, instance_changed (never an instance ID), backup_key and
    backup_at (the backup that was restored), rows_at_backup and checksum_at_backup (what
    `prepare` recorded), late_rows, rows_before, disaster_at, restore_started_at,
    verified_at, rows_after, checksum_after, rows_lost = rows_before - rows_after,
    approval_wait_seconds (both session approvals; null on a warm node),
    rpo_seconds = disaster_at - T_backup (T_backup: dump start in backup_key),
    rto_seconds = verified_at - disaster_at, verdict, notes.
    verdict is "pass" when checksum_after equals checksum_at_backup and rows_lost equals
    late_rows, else "fail" (also when a step failed and a value is missing: null).
`silent-stop` (Phase 7): inject (timer stopped) -> poll the alerts profile for BackupTooOld
(at most --window) -> verify (rule loaded?) -> cleanup -> verify -> poll until resolved (only
when the rule exists). Writes results/<UTC>-silent-stop-run<N>.json: drill, run, rule_present,
inject_at, last_success_at, detected, pending_at, firing_at, detection_seconds_from_inject,
detection_seconds_from_last_success, observation_window_seconds, recovered_at, resolved_at,
verdict. verdict is "pass" when the run behaved as hypothesised: with the rule, it fired
within the maximum of drills/silent-stop/expected.json (counted from the last success) and
resolved; without the rule, nothing fired in the window (the finding of run 1).

Uses the AWS CLI (no SDK), like tools/session.py: --profile (default
project44-rl-operator), region eu-north-1. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import redact  # noqa: E402
import session  # noqa: E402  (stop and start the node: the owner's approvals)

PROJECT = "project44"
REGION = "eu-north-1"
PROFILE = f"{PROJECT}-rl-operator"
DOC_DRILL = f"{PROJECT}-rl-drill"
DOC_EVIDENCE = f"{PROJECT}-rl-evidence"
DRILLS = ("disk-full", "oom-kill", "bad-release")
PROFILES = ("cluster", "pod", "node", "alerts", "changes", "backup")
FLOW_DRILLS = ("restore-db", "silent-stop")  # each has its own flow, not `run`
FOR_SECONDS = 60  # every rule in deploy/alerts has "for: 1m" (checked by a test)
POLL_SECONDS = 10
TERMINAL = {"Success", "Failed", "Cancelled", "TimedOut", "Cancelling", "Undeliverable", "Terminated",
            "DeliveryTimedOut", "ExecutionTimedOut"}


class DrillError(Exception):
    pass


def utc_now() -> datetime:
    return datetime.now(UTC)


def iso(t: datetime | None) -> str | None:
    return None if t is None else t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def parse_ts(s: str | None) -> datetime | None:
    if not s or s == "?":
        return None
    s = s.strip().replace("Z", "+00:00")
    # Prometheus gives nanoseconds; datetime takes at most microseconds.
    s = re.sub(r"(\.\d{6})\d+", r"\1", s)
    return datetime.fromisoformat(s).astimezone(UTC)


def log(msg: str) -> None:
    print(f"{iso(utc_now())} {redact.redact(msg)[0]}", flush=True)


def run(cmd: list[str]) -> str:
    """Run a command, return stdout; errors are redacted (AWS errors name the account)."""
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except FileNotFoundError:
        raise DrillError(f"{cmd[0]} not found on PATH: run this in the WSL distribution with the AWS CLI") from None
    if result.returncode != 0:
        msg = result.stderr.strip() or result.stdout.strip()
        raise DrillError(redact.redact(f"{cmd[0]} {' '.join(cmd[1:3])} failed: {msg}")[0])
    return result.stdout


# ---------------------------------------------------------------- SSM


@dataclass
class Invocation:
    status: str
    code: int
    stdout: str
    stderr: str = ""

    @property
    def events(self) -> list[dict]:
        return parse_events(self.stdout)


class Aws:
    def __init__(self, profile: str = PROFILE, region: str = REGION, runner=run, sleep=time.sleep):
        self.profile, self.region, self.runner, self.sleep = profile, region, runner, sleep

    def _aws(self, *args: str) -> dict:
        out = self.runner(["aws", *args, "--profile", self.profile, "--region", self.region, "--output", "json"])
        return json.loads(out or "{}")

    def instance(self) -> str:
        data = self._aws("ec2", "describe-instances", "--filters",
                         f"Name=tag:Project,Values={PROJECT}", "Name=instance-state-name,Values=running")
        ids = [i["InstanceId"] for r in data.get("Reservations", []) for i in r.get("Instances", [])]
        if len(ids) != 1:
            raise DrillError(f"expected one running node, found {len(ids)}: start a session first")
        return ids[0]

    def ssm(self, instance: str, document: str, params: dict[str, str], timeout: float = 660) -> Invocation:
        data = self._aws("ssm", "send-command", "--instance-ids", instance, "--document-name", document,
                         "--parameters", json.dumps({k: [v] for k, v in params.items()}))
        command = data["Command"]["CommandId"]
        deadline = time.monotonic() + timeout
        while True:
            self.sleep(2)
            try:
                inv = self._aws("ssm", "get-command-invocation", "--command-id", command, "--instance-id", instance)
            except DrillError as e:
                if "InvocationDoesNotExist" not in str(e) or time.monotonic() > deadline:
                    raise
                continue
            status = inv.get("StatusDetails") or inv.get("Status", "")
            if inv.get("Status") in TERMINAL or status in TERMINAL:
                return Invocation(inv.get("Status", status), int(inv.get("ResponseCode", -1)),
                                  inv.get("StandardOutputContent", ""), inv.get("StandardErrorContent", ""))
            if time.monotonic() > deadline:
                raise DrillError(f"{document} {params} still {status} after {timeout:.0f} s")

    def drill(self, instance: str, drill: str, step: str, before: str | None = None,
              timeout: float = 660) -> Invocation:
        params = {"Drill": drill, "Step": step}
        if before and before != "none":  # only restore-db restore reads it
            params["Before"] = before
        return self.ssm(instance, DOC_DRILL, params, timeout=timeout)

    def evidence(self, instance: str, profile: str, pod: str = "none") -> Invocation:
        return self.ssm(instance, DOC_EVIDENCE, {"Profile": profile, "Pod": pod}, timeout=180)


# ---------------------------------------------------------------- parsing


def parse_events(text: str) -> list[dict]:
    events = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return events


def first(events: list[dict], name: str) -> dict | None:
    return next((e for e in events if e.get("event") == name), None)


def section_lines(events: list[dict], name: str) -> list[dict]:
    """The JSON lines inside every section <name> (the alerts profile's active, history)."""
    return [x for e in events if e.get("event") == "section" and e.get("name") == name
            for x in parse_events(e.get("text", ""))]


def active(events: list[dict]) -> list[dict]:
    return section_lines(events, "active")


@dataclass
class AlertTimes:
    pending: datetime | None = None
    firing: datetime | None = None
    resolved: datetime | None = None


def pending_since(polls: list[dict], alerts: list[str], not_before: datetime) -> dict[str, datetime]:
    """Earliest activeAt per expected alert, from the polls, at or after not_before."""
    found: dict[str, datetime] = {}
    for a in polls:
        t = parse_ts(a.get("since"))
        if a.get("alert") in alerts and t and t >= not_before:
            found[a["alert"]] = min(t, found.get(a["alert"], t))
    return found


def firing_end(history: list[dict], alert: str, after: datetime) -> datetime | None:
    """End of the last firing interval of an alert that started at or after `after`."""
    ends = [parse_ts(iv[1]) for h in history if h.get("alert") == alert and h.get("state") == "firing"
            for iv in h.get("intervals", []) if parse_ts(iv[0]) and parse_ts(iv[0]) >= after]
    return max(ends) if ends else None


def alert_times(alerts: list[str], polls: list[dict], seen_firing: set[str], history: list[dict],
                not_before: datetime, for_seconds: int = FOR_SECONDS) -> dict[str, AlertTimes]:
    since = pending_since(polls, alerts, not_before)
    out = {}
    for a in alerts:
        t = AlertTimes(pending=since.get(a))
        if t.pending and a in seen_firing:
            t.firing = t.pending + timedelta(seconds=for_seconds)
            t.resolved = firing_end(history, a, t.pending)
        out[a] = t
    return out


def seconds(a: datetime | None, b: datetime | None) -> float | None:
    return None if a is None or b is None else round((b - a).total_seconds(), 1)


# ---------------------------------------------------------------- one run


def next_run_id(results: Path, drill: str, today: str, run: int | None) -> str:
    if run is None:
        done = list(results.glob(f"*-{drill}-*.json"))
        run = 1 + max((int(p.stem.rsplit("-", 1)[1]) for p in done if p.stem.rsplit("-", 1)[1].isdigit()),
                      default=0)
    return f"{today}-{drill}-{run}"


@dataclass
class Recorder:
    raw: Path
    n: int = 0
    files: list[Path] = field(default_factory=list)

    def save(self, name: str, inv: Invocation) -> None:
        self.n += 1
        self.raw.mkdir(parents=True, exist_ok=True)
        f = self.raw / f"{self.n:02d}-{name}.jsonl"
        f.write_text(inv.stdout if inv.stdout.endswith("\n") or not inv.stdout else inv.stdout + "\n",
                     encoding="utf-8", newline="\n")
        if inv.stderr.strip():
            (self.raw / f"{self.n:02d}-{name}.stderr.txt").write_text(inv.stderr, encoding="utf-8", newline="\n")
        self.files.append(f)

    def append(self, name: str, inv: Invocation, poll: int) -> None:
        self.raw.mkdir(parents=True, exist_ok=True)
        f = self.raw / f"{name}.jsonl"
        with f.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps({"event": "poll", "n": poll}) + "\n" + inv.stdout.rstrip("\n") + "\n")


def wait_alerts(aws: Aws, inst: str, rec: Recorder, name: str, alerts: list[str], until_firing: bool,
                timeout: float, clock=time.monotonic,
                poll: float = POLL_SECONDS) -> tuple[list[dict], set[str], bool]:
    """Poll the alerts profile. until_firing: all alerts firing; else: none of them active."""
    polls: list[dict] = []
    seen_firing: set[str] = set()
    deadline = clock() + timeout
    n = 0
    while True:
        n += 1
        inv = aws.evidence(inst, "alerts")
        rec.append(name, inv, n)
        now = active(inv.events)
        polls += now
        states = {a["alert"]: a.get("state") for a in now if a.get("alert") in alerts}
        seen_firing |= {a for a, s in states.items() if s == "firing"}
        if until_firing and seen_firing >= set(alerts):
            return polls, seen_firing, True
        if not until_firing and not states:
            return polls, seen_firing, True
        if clock() > deadline:
            return polls, seen_firing, False
        aws.sleep(poll)


def run_drill(aws: Aws, drill: str, root: Path = ROOT, run: int | None = None, now=utc_now) -> dict:
    expected = json.loads((root / "drills" / drill / "expected.json").read_text(encoding="utf-8"))
    alerts: list[str] = expected["alerts"]
    results = root / "results"
    run_id = next_run_id(results, drill, now().strftime("%Y-%m-%d"), run)
    if (results / f"{run_id}.json").exists():
        raise DrillError(f"results/{run_id}.json exists: choose another --run")
    rec = Recorder(results / "raw" / run_id)
    inst = aws.instance()
    log(f"{run_id}: node found, evidence before")

    rec.save("before-cluster", aws.evidence(inst, "cluster"))
    before = aws.evidence(inst, "alerts")
    rec.save("before-alerts", before)
    busy = sorted({a["alert"] for a in active(before.events) if a.get("alert") in alerts})
    if busy:
        raise DrillError(f"already active: {', '.join(busy)}; wait until it resolves")

    log(f"{drill} inject")
    inj = aws.drill(inst, drill, "inject")
    rec.save("inject", inj)
    if inj.code != 0:
        rec.save("cleanup", aws.drill(inst, drill, "cleanup"))
        raise DrillError(f"inject failed (exit {inj.code}); cleanup ran; see {rec.raw}")
    start = parse_ts((first(inj.events, "inject_start") or first(inj.events, "injected") or {}).get("ts"))
    t_inject = parse_ts((first(inj.events, "injected") or {}).get("ts"))
    log(f"injected at {iso(t_inject)}; waiting for {', '.join(alerts)}")

    detect_timeout = 2 * expected["detection_seconds"]["max"] + 60
    _, seen, fired = wait_alerts(aws, inst, rec, "poll-firing", alerts, True, detect_timeout)
    log("all expected alerts firing" if fired else f"timeout: only {sorted(seen) or 'none'} fired")

    log(f"{drill} cleanup")
    cln = aws.drill(inst, drill, "cleanup")
    rec.save("cleanup", cln)
    ver = aws.drill(inst, drill, "verify")
    rec.save("verify", ver)
    health = first(ver.events, "health") or {}
    log(f"health after cleanup: {health.get('ok')} (leftovers: {health.get('leftovers')})")

    resolve_timeout = 2 * expected["resolve_seconds"]["max"] + 120
    _, _, gone = wait_alerts(aws, inst, rec, "poll-resolved", alerts, False, resolve_timeout)
    log("alerts resolved" if gone else "timeout: alerts still active")
    rec.save("after-alerts", aws.evidence(inst, "alerts"))
    rec.save("after-cluster", aws.evidence(inst, "cluster"))

    evidence_dir = results / "evidence" / run_id
    redact.main([str(rec.raw), "--out", str(evidence_dir)])
    result = build_result(run_id, drill, expected, evidence_dir, start)
    result["detected"] = fired
    result["resolved_in_time"] = gone
    (results / f"{run_id}.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n")
    log(f"results/{run_id}.json written")
    return result


def read_events(path: Path) -> list[dict]:
    return parse_events(path.read_text(encoding="utf-8")) if path.exists() else []


def build_result(run_id: str, drill: str, expected: dict, evidence: Path, start: datetime | None) -> dict:
    """The result, from the redacted evidence only."""
    def ev(suffix: str) -> list[dict]:
        return [e for f in sorted(evidence.glob(f"*{suffix}.jsonl")) for e in read_events(f)]

    inj, cln, ver = ev("-inject"), ev("-cleanup"), ev("-verify")
    polls = section_lines(read_events(evidence / "poll-firing.jsonl"), "active")
    polls_after = section_lines(read_events(evidence / "poll-resolved.jsonl"), "active")
    seen = {a["alert"] for a in polls if a.get("state") == "firing"}
    history = section_lines(ev("-after-alerts"), "history")

    t_inject = parse_ts((first(inj, "injected") or {}).get("ts"))
    mitigated = first(cln, "mitigated") or first(cln, "cleaned") or {}
    t_mitigated = parse_ts(mitigated.get("ts"))
    not_before = (start or t_inject or datetime.min.replace(tzinfo=UTC)) - timedelta(seconds=FOR_SECONDS)
    times = alert_times(expected["alerts"], polls + polls_after, seen, history, not_before)

    per_alert = {}
    ok_detect = ok_resolve = True
    for a, t in times.items():
        s = {
            "inject_to_firing": seconds(t_inject, t.firing),
            "firing_to_mitigated": seconds(t.firing, t_mitigated),
            "mitigated_to_resolved": seconds(t_mitigated, t.resolved),
        }
        per_alert[a] = {"pending": iso(t.pending), "firing": iso(t.firing), "resolved": iso(t.resolved),
                        "seconds": s}
        if s["inject_to_firing"] is None or s["inject_to_firing"] > expected["detection_seconds"]["max"]:
            ok_detect = False
        if s["mitigated_to_resolved"] is None or s["mitigated_to_resolved"] > expected["resolve_seconds"]["max"]:
            ok_resolve = False
    injected = first(inj, "injected") or {}
    health = first(ver, "health") or {}
    return {
        "schema": 1,
        "run": run_id,
        "drill": drill,
        "t_inject": iso(t_inject),
        "killed_at": injected.get("killed_at"),
        "t_mitigated": iso(t_mitigated),
        "mitigated_by": mitigated.get("event"),
        "alerts": per_alert,
        "expected": {k: expected[k] for k in ("detect_from", "detection_seconds", "resolve_seconds")},
        "within_max": {"detection": ok_detect, "resolve": ok_resolve},
        "health_after_cleanup": health.get("ok") == "true",
        "leftovers_after_cleanup": health.get("leftovers"),
        "evidence": f"results/evidence/{run_id}/",
    }


# ---------------------------------------------------------------- restore-db and silent-stop

LATE_ROWS = 5  # drills/restore-db/inject.sh writes this many rows after the backup
KEY_TIME = re.compile(r"app-(\d{8}T\d{6}Z)\.sql\.gz$")
BACKUP_ALERT = "BackupTooOld"
RUN_NAME = "{stamp}-{drill}-run{run}"
CLUSTER_TIMEOUT = 1200  # a fresh node: k3s, Flux, postgres and the app (seconds)
RESTORE_TIMEOUT = 960  # the SSM document allows 900 s


def key_time(key: str | None) -> datetime | None:
    """T_backup: the dump start in a key postgres/app/app-<yyyymmddTHHMMSSZ>.sql.gz."""
    m = KEY_TIME.search(key or "")
    return datetime.strptime(m.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC) if m else None


def whole(value: float | None) -> int | None:
    return None if value is None else int(round(value))


def to_int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def restore_verdict(checksum_at_backup: str | None, checksum_after: str | None,
                    rows_lost: int | None, late_rows: int | None) -> str:
    """D15: a pass means the restored data is exactly the backup's, and the loss is the late rows."""
    ok = (checksum_at_backup and checksum_after == checksum_at_backup
          and rows_lost is not None and late_rows is not None and rows_lost == late_rows)
    return "pass" if ok else "fail"


def build_restore_record(run: int, fresh_node: bool, instance_changed: bool, ev: dict[str, list[dict]],
                         approval_wait: float | None = None, notes: str = "") -> dict:
    """The PLAN.md section 8 record, from the events of the redacted step outputs.

    ev maps the step (prepare, inject, restore) to its events. A step that failed leaves its
    values null, and the verdict is then fail.
    """
    prep = first(ev.get("prepare", []), "prepared") or {}
    inj = first(ev.get("inject", []), "injected") or {}
    res = first(ev.get("restore", []), "restored") or {}
    rows_before, rows_after = to_int(inj.get("rows_before")), to_int(res.get("rows_after"))
    rows_lost = None if rows_before is None or rows_after is None else rows_before - rows_after
    late_rows = to_int(inj.get("late_rows"))
    disaster, verified = parse_ts(inj.get("disaster_at")), parse_ts(res.get("verified_at"))
    t_backup = key_time(res.get("backup_key"))
    return {
        "drill": "restore-db",
        "run": run,
        "fresh_node": fresh_node,
        "instance_changed": instance_changed,
        "backup_key": res.get("backup_key"),
        "backup_at": res.get("backup_at"),
        "rows_at_backup": to_int(prep.get("rows")),
        "checksum_at_backup": prep.get("checksum"),
        "late_rows": late_rows,
        "rows_before": rows_before,
        "disaster_at": inj.get("disaster_at"),
        "restore_started_at": res.get("restore_started_at"),
        "verified_at": res.get("verified_at"),
        "rows_after": rows_after,
        "checksum_after": res.get("checksum_after"),
        "rows_lost": rows_lost,
        "approval_wait_seconds": whole(approval_wait),
        "rpo_seconds": whole(seconds(t_backup, disaster)),
        "rto_seconds": whole(seconds(disaster, verified)),
        "verdict": restore_verdict(prep.get("checksum"), res.get("checksum_after"), rows_lost, late_rows),
        "notes": notes,
    }


def parse_window(text: str) -> int:
    """30m, 90s, 2h or plain seconds."""
    m = re.fullmatch(r"(\d+)([smh]?)", text.strip())
    if not m:
        raise DrillError(f"bad window {text!r}: use 30m, 90s, 2h or seconds")
    return int(m.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600}[m.group(2)]


def build_silent_stop_record(run: int, ev: dict[str, list[dict]], expected: dict, window: int,
                             alerts: list[dict], seen_firing: bool, history: list[dict]) -> dict:
    """The silent-stop record (PLAN.md section 8), from the redacted outputs.

    alerts: the polled active alerts. The verdict is "pass" when the run behaved as hypothesised.
    """
    inj = first(ev.get("inject", []), "injected") or {}
    during = first(ev.get("verify-during", []), "state") or {}
    mitigated = first(ev.get("cleanup", []), "mitigated") or {}
    t_inject = parse_ts(inj.get("ts"))
    last = parse_ts(inj.get("last_success_at"))
    rule_present = during.get("rule_present") == "true"
    not_before = (t_inject or datetime.min.replace(tzinfo=UTC)) - timedelta(seconds=FOR_SECONDS)
    t = alert_times([BACKUP_ALERT], alerts, {BACKUP_ALERT} if seen_firing else set(), history, not_before)[BACKUP_ALERT]
    from_inject, from_last = seconds(t_inject, t.firing), seconds(last, t.firing)
    detected = t.firing is not None
    if rule_present:
        ok = (detected and from_last is not None and from_last <= expected["detection_seconds"]["max"]
              and t.resolved is not None)
    else:
        ok = not detected
    return {
        "drill": "silent-stop",
        "run": run,
        "rule_present": rule_present,
        "inject_at": iso(t_inject),
        "last_success_at": iso(last),
        "detected": detected,
        "pending_at": iso(t.pending),
        "firing_at": iso(t.firing),
        "detection_seconds_from_inject": whole(from_inject),
        "detection_seconds_from_last_success": whole(from_last),
        "observation_window_seconds": window,
        "recovered_at": iso(parse_ts(mitigated.get("ts"))),
        "resolved_at": iso(t.resolved),
        "verdict": "pass" if ok else "fail",
    }


def cluster_ready(events: list[dict]) -> bool:
    """postgres-0 (namespace db) and an app pod (namespace app) are Running and ready."""
    text = "\n".join(e.get("text", "") for e in events if e.get("event") == "section" and e.get("name") == "pods")
    db = app = False
    for ln in text.splitlines():
        cols = ln.split()
        if len(cols) < 4 or cols[2] != "Running":
            continue
        ready = all(x == "true" for x in cols[3].split(","))
        db |= ready and cols[0] == "db" and cols[1] == "postgres-0"
        app |= ready and cols[0] == "app" and cols[1].startswith("app-")
    return db and app


def wait_cluster(aws: Aws, inst: str, rec: Recorder, timeout: float = CLUSTER_TIMEOUT,
                 clock=time.monotonic, poll: float = POLL_SECONDS) -> float:
    """Poll the cluster evidence of the new node until postgres-0 and the app are ready (seconds)."""
    start = clock()
    n = 0
    while True:
        n += 1
        try:
            inv = aws.evidence(inst, "cluster")
        except DrillError as err:  # the agent or kubectl is not up yet
            log(f"cluster not readable yet: {err}")
        else:
            rec.append("poll-cluster", inv, n)
            if cluster_ready(inv.events):
                return round(clock() - start, 1)
        if clock() - start > timeout:
            raise DrillError(f"postgres-0 and the app not ready {timeout:.0f} s after the node started")
        aws.sleep(poll)


class GhSessions:
    """session.py's helpers for stop and start; returns how long each approval took."""

    def __init__(self, profile: str, runner=session.run):
        self.profile, self.runner = profile, runner

    def approval_wait(self, run_id: int) -> float | None:
        """From the run's creation to the start of its first job (the environment's approval)."""
        data = json.loads(self.runner(["gh", "run", "view", str(run_id), "-R", session.REPO,
                                       "--json", "createdAt,jobs"]) or "{}")
        started = [parse_ts(j["startedAt"]) for j in data.get("jobs", [])
                   if j.get("startedAt") and not j["startedAt"].startswith("0001")]
        return seconds(parse_ts(data.get("createdAt")), min(started)) if started else None

    def _cycle(self, action: str) -> dict:
        try:
            since = session.utc_now()
            session.dispatch(action, self.runner)
            run_id = session.find_run(since, self.runner)
            session.watch(run_id)
            if action == "start":
                session.wait_started(self.profile, 900, self.runner)
            else:
                session.wait_stopped(self.profile, 900, self.runner)
            return {"approval_wait_seconds": self.approval_wait(run_id)}
        except session.SessionError as err:
            raise DrillError(redact.redact(f"session {action}: {err}")[0]) from None

    def stop(self) -> dict:
        return self._cycle("stop")

    def start(self) -> dict:
        return self._cycle("start")


def next_run_number(results: Path, drill: str, run: int | None) -> int:
    done = [int(m.group(1)) for p in results.glob(f"*-{drill}-run*.json")
            if (m := re.search(r"-run(\d+)$", p.stem))]
    if run is None:
        return 1 + max(done, default=0)
    if run in done:
        raise DrillError(f"a result for {drill} run {run} exists: choose another --run")
    return run


def read_steps(evidence: Path, names: dict[str, str]) -> dict[str, list[dict]]:
    """name -> the events of the redacted file(s) NN-<file>.jsonl."""
    return {name: [e for f in sorted(evidence.glob(f"*-{suffix}.jsonl")) for e in read_events(f)]
            for name, suffix in names.items()}


def write_record(results: Path, stem: str, record: dict) -> Path:
    results.mkdir(parents=True, exist_ok=True)
    path = results / f"{stem}.json"
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8", newline="\n")
    problems = redact.check([str(path)])
    if problems:
        path.unlink()
        raise DrillError(f"the record would hold something redact.py masks ({', '.join(problems)}): not written")
    return path


def run_restore_db(aws: Aws, root: Path = ROOT, run: int | None = None, fresh_node: bool = False,
                   inject_delay: float | None = None, now=utc_now, sessions=None,
                   clock=time.monotonic) -> dict:
    results = root / "results"
    n = next_run_number(results, "restore-db", run)
    stem = RUN_NAME.format(stamp=now().strftime("%Y%m%dT%H%M%SZ"), drill="restore-db", run=n)
    delay = (240 if n == 2 else 0) if inject_delay is None else inject_delay  # run 2: RPO close to 5 min
    rec = Recorder(results / "raw" / stem)
    inst = aws.instance()
    log(f"{stem}: node found, evidence before")
    rec.save("before-backup", aws.evidence(inst, "backup"))
    rec.save("before-cluster", aws.evidence(inst, "cluster"))

    log("restore-db prepare (waits for the next backup, up to 6 minutes)")
    prep = aws.drill(inst, "restore-db", "prepare", timeout=600)
    rec.save("prepare", prep)
    if prep.code != 0:
        rec.save("cleanup", aws.drill(inst, "restore-db", "cleanup"))
        raise DrillError(f"prepare failed (exit {prep.code}); cleanup ran; see {rec.raw}")
    if delay:
        log(f"waiting {delay:.0f} s before the disaster")
        aws.sleep(delay)

    log("restore-db inject (the database is dropped)")
    inj = aws.drill(inst, "restore-db", "inject")
    rec.save("inject", inj)
    injected = first(inj.events, "injected") or {}
    if inj.code != 0 or not injected.get("disaster_at"):
        raise DrillError(f"inject failed (exit {inj.code}); the node keeps its state, see {rec.raw}. "
                         "If the database app is gone, restore it with the restore step and a Before "
                         "time after the last good backup; cleanup alone does not bring it back")
    disaster_at = injected["disaster_at"]

    before = None
    approvals: list[float] = []
    notes = ""
    changed = False
    if fresh_node:
        sessions = sessions or GhSessions(aws.profile)
        log("session stop and start: approve both runs in the environment 'infra'")
        t0 = clock()
        for action in (sessions.stop, sessions.start):
            wait = action().get("approval_wait_seconds")
            if wait is not None:
                approvals.append(wait)
        new = aws.instance()
        changed = new != inst
        inst = new
        t_node = clock() - t0
        ready = wait_cluster(aws, inst, rec, clock=clock)
        notes = (f"session stop and start {t_node:.0f} s including approvals "
                 f"{sum(approvals):.0f} s; postgres-0 and the app ready {ready:.0f} s after the node was up")
        before = disaster_at  # the new node has no stored disaster_at
    log(f"restore-db restore (Before {before or 'stored'})")
    res = aws.drill(inst, "restore-db", "restore", before=before, timeout=RESTORE_TIMEOUT)
    rec.save("restore", res)
    if res.code != 0:
        log(f"restore failed (exit {res.code}): the record will say fail")
    rec.save("verify", aws.drill(inst, "restore-db", "verify"))
    rec.save("cleanup", aws.drill(inst, "restore-db", "cleanup"))
    rec.save("after-backup", aws.evidence(inst, "backup"))
    rec.save("after-cluster", aws.evidence(inst, "cluster"))

    evidence_dir = results / "evidence" / stem
    redact.main([str(rec.raw), "--out", str(evidence_dir)])
    steps = read_steps(evidence_dir, {"prepare": "prepare", "inject": "inject", "restore": "restore"})
    record = build_restore_record(n, fresh_node, changed, steps, sum(approvals) if approvals else None, notes)
    write_record(results, stem, record)
    log(f"results/{stem}.json written: {record['verdict']}, RPO {record['rpo_seconds']} s, "
        f"RTO {record['rto_seconds']} s")
    return record


def run_silent_stop(aws: Aws, root: Path = ROOT, run: int | None = None, window: int = 1800,
                    now=utc_now, clock=time.monotonic) -> dict:
    expected = json.loads((root / "drills" / "silent-stop" / "expected.json").read_text(encoding="utf-8"))
    results = root / "results"
    n = next_run_number(results, "silent-stop", run)
    stem = RUN_NAME.format(stamp=now().strftime("%Y%m%dT%H%M%SZ"), drill="silent-stop", run=n)
    rec = Recorder(results / "raw" / stem)
    inst = aws.instance()
    log(f"{stem}: node found, evidence before")
    rec.save("before-backup", aws.evidence(inst, "backup"))
    rec.save("before-cluster", aws.evidence(inst, "cluster"))
    before = aws.evidence(inst, "alerts")
    rec.save("before-alerts", before)
    if any(a.get("alert") == BACKUP_ALERT for a in active(before.events)):
        raise DrillError(f"already active: {BACKUP_ALERT}; wait until it resolves")

    log("silent-stop inject (the backup timer is stopped)")
    inj = aws.drill(inst, "silent-stop", "inject")
    rec.save("inject", inj)
    if inj.code != 0:
        rec.save("cleanup", aws.drill(inst, "silent-stop", "cleanup"))
        raise DrillError(f"inject failed (exit {inj.code}); cleanup ran; see {rec.raw}")
    log(f"injected; watching for {BACKUP_ALERT} for up to {window} s")
    try:
        _, _, fired = wait_alerts(aws, inst, rec, "poll-firing", [BACKUP_ALERT], True, window,
                                  clock=clock, poll=30)
        log(f"{BACKUP_ALERT} firing" if fired else f"{BACKUP_ALERT} did not fire in the window")
        # What the owner would have seen without an alert: the backup profile and the metric age.
        rec.save("during-backup", aws.evidence(inst, "backup"))
        during = aws.drill(inst, "silent-stop", "verify")
        rec.save("verify-during", during)
    except BaseException:
        # The timer is stopped on the node: never leave it so, whatever failed here.
        try:
            rec.save("cleanup", aws.drill(inst, "silent-stop", "cleanup"))
            log("cleanup ran after the failure; the timer is started again")
        except Exception as exc:  # noqa: BLE001 - report both, keep the first error
            log(f"cleanup after the failure failed too ({type(exc).__name__}): "
                "run the silent-stop cleanup step by hand")
        raise

    log("silent-stop cleanup (the timer is started, waits for one backup)")
    rec.save("cleanup", aws.drill(inst, "silent-stop", "cleanup"))
    ver = aws.drill(inst, "silent-stop", "verify")
    rec.save("verify", ver)
    log(f"health after cleanup: {(first(ver.events, 'health') or {}).get('ok')}")

    if (first(during.events, "state") or {}).get("rule_present") == "true":
        _, _, gone = wait_alerts(aws, inst, rec, "poll-resolved", [BACKUP_ALERT], False,
                                 2 * expected["resolve_seconds"]["max"] + 120, clock=clock, poll=30)
        log("alert resolved" if gone else "timeout: alert still active")
    rec.save("after-alerts", aws.evidence(inst, "alerts"))
    rec.save("after-backup", aws.evidence(inst, "backup"))

    evidence_dir = results / "evidence" / stem
    redact.main([str(rec.raw), "--out", str(evidence_dir)])
    steps = read_steps(evidence_dir, {"inject": "inject", "verify-during": "verify-during", "cleanup": "cleanup"})
    seen_polls = section_lines(read_events(evidence_dir / "poll-firing.jsonl"), "active")
    after_polls = section_lines(read_events(evidence_dir / "poll-resolved.jsonl"), "active")
    history = section_lines(read_steps(evidence_dir, {"a": "after-alerts"})["a"], "history")
    firing = any(a.get("alert") == BACKUP_ALERT and a.get("state") == "firing" for a in seen_polls)
    record = build_silent_stop_record(n, steps, expected, window, seen_polls + after_polls, firing, history)
    write_record(results, stem, record)
    log(f"results/{stem}.json written: {record['verdict']}")
    return record


# ---------------------------------------------------------------- main


def main(argv: list[str] | None = None, aws: Aws | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--profile", default=PROFILE)
    ap.add_argument("--region", default=REGION)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run one drill and record its result")
    r.add_argument("drill", choices=DRILLS)
    r.add_argument("--run", type=int, help="run number (default: next free for this drill)")
    rd = sub.add_parser("restore-db", help="prepare, inject, restore, verify: RPO and RTO of a restore")
    rd.add_argument("--run", type=int, help="run number (default: next free)")
    rd.add_argument("--fresh-node", action="store_true", help="stop and start the session between inject and restore")
    rd.add_argument("--inject-delay", type=float, help="seconds between prepare and inject (default: 240 in run 2, else 0)")
    ss = sub.add_parser("silent-stop", help="stop the backup timer and see whether BackupTooOld fires")
    ss.add_argument("--run", type=int, help="run number (default: next free)")
    ss.add_argument("--window", default="30m", help="how long to wait for the alert (default 30m)")
    e = sub.add_parser("evidence", help="print one evidence profile (redacted)")
    # dest differs from --profile (the AWS profile), which it would overwrite.
    e.add_argument("evidence_profile", metavar="profile", choices=PROFILES)
    e.add_argument("--pod", default="none")
    sub.add_parser("check-denied", help="AWS-RunShellScript must be denied for this profile")
    args = ap.parse_args(argv)
    aws = aws or Aws(args.profile, args.region)
    try:
        if args.cmd == "run":
            result = run_drill(aws, args.drill, run=args.run)
            print(json.dumps(result["within_max"] | {"health_after_cleanup": result["health_after_cleanup"]}))
            ok = all(result["within_max"].values()) and result["health_after_cleanup"]
            return 0 if ok else 1
        if args.cmd == "restore-db":
            record = run_restore_db(aws, run=args.run, fresh_node=args.fresh_node, inject_delay=args.inject_delay)
            print(json.dumps({k: record[k] for k in ("verdict", "rpo_seconds", "rto_seconds", "rows_lost")}))
            return 0 if record["verdict"] == "pass" else 1
        if args.cmd == "silent-stop":
            record = run_silent_stop(aws, run=args.run, window=parse_window(args.window))
            print(json.dumps({k: record[k] for k in ("verdict", "rule_present", "detected",
                                                      "detection_seconds_from_last_success")}))
            return 0 if record["verdict"] == "pass" else 1
        inst = aws.instance()
        if args.cmd == "evidence":
            inv = aws.evidence(inst, args.evidence_profile, args.pod)
            print(redact.redact(inv.stdout)[0], end="")
            return 0 if inv.code == 0 else 1
        try:
            aws.ssm(inst, "AWS-RunShellScript", {"commands": "true"}, timeout=60)
        except DrillError as err:
            if "AccessDenied" in str(err):
                log("AWS-RunShellScript: denied, as it must be")
                return 0
            raise
        log("AWS-RunShellScript was allowed: the operator role is too broad")
        return 1
    except DrillError as err:
        log(f"error: {err}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
