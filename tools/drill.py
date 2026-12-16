#!/usr/bin/env python3
"""Run one drill on the node through SSM and record when its alerts fired.

Usage (the owner, in WSL, with the operator profile from the bootstrap output):
    python3 tools/drill.py run <drill> [--run N]     # disk-full | oom-kill | bad-release
    python3 tools/drill.py evidence <profile> [--pod NAME]   # one evidence profile
    python3 tools/drill.py check-denied              # AWS-RunShellScript must be denied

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

PROJECT = "project44"
REGION = "eu-north-1"
PROFILE = f"{PROJECT}-rl-operator"
DOC_DRILL = f"{PROJECT}-rl-drill"
DOC_EVIDENCE = f"{PROJECT}-rl-evidence"
DRILLS = ("disk-full", "oom-kill", "bad-release")
PROFILES = ("cluster", "pod", "node", "alerts", "changes")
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

    def drill(self, instance: str, drill: str, step: str) -> Invocation:
        return self.ssm(instance, DOC_DRILL, {"Drill": drill, "Step": step})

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
                not_before: datetime) -> dict[str, AlertTimes]:
    since = pending_since(polls, alerts, not_before)
    out = {}
    for a in alerts:
        t = AlertTimes(pending=since.get(a))
        if t.pending and a in seen_firing:
            t.firing = t.pending + timedelta(seconds=FOR_SECONDS)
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
                timeout: float, clock=time.monotonic) -> tuple[list[dict], set[str], bool]:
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
        aws.sleep(POLL_SECONDS)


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


# ---------------------------------------------------------------- main


def main(argv: list[str] | None = None, aws: Aws | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--profile", default=PROFILE)
    ap.add_argument("--region", default=REGION)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run one drill and record its result")
    r.add_argument("drill", choices=DRILLS)
    r.add_argument("--run", type=int, help="run number (default: next free for this drill)")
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
