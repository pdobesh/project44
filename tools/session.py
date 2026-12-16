#!/usr/bin/env python3
"""Start or stop the lab node and wait until it is there (or gone).

Usage:
    python tools/session.py start      # run session.yml start, wait for the node
    python tools/session.py stop       # run session.yml stop, wait until it is gone
    python tools/session.py status     # what is running now

`start` and `stop` dispatch .github/workflows/session.yml on main. The run waits for the
owner's approval in the environment "infra" (GitHub sends a notification). Then this tool
polls AWS read-only until the node is running and its SSM agent is online (start), or
until no node of the project is left (stop). Timestamps are UTC.

Needs `gh` (logged in, allowed to run workflows) and the AWS CLI. AWS calls are reads
only (ec2:DescribeInstances, ssm:DescribeInstanceInformation); the profile comes from
--profile, else AWS_PROFILE, else "default".

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime

REPO = "pdobesh/project44"
PROJECT = "project44"
WORKFLOW = "session.yml"
REGION = "eu-north-1"

# EC2 states that count as "the node exists" (not yet terminated).
LIVE_STATES = ("pending", "running", "stopping", "stopped", "shutting-down")


class SessionError(Exception):
    pass


def utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(msg: str) -> None:
    print(f"{utc_now()} {msg}", flush=True)


def run(cmd: list[str]) -> str:
    """Run a command and return stdout; raise SessionError with stderr on failure."""
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise SessionError(f"{cmd[0]} failed: {result.stderr.strip() or result.stdout.strip()}")
    return result.stdout


# ---------------------------------------------------------------- GitHub


def dispatch(action: str, runner=run) -> None:
    runner(["gh", "workflow", "run", WORKFLOW, "-R", REPO, "--ref", "main", "-f", f"action={action}"])


def pick_run(runs: list[dict], since: str) -> int | None:
    """The newest workflow_dispatch run created at or after `since` (ISO UTC)."""
    fresh = [r for r in runs if r.get("event") == "workflow_dispatch" and r.get("createdAt", "") >= since]
    if not fresh:
        return None
    return max(fresh, key=lambda r: r["createdAt"])["databaseId"]


def find_run(since: str, runner=run, attempts: int = 30, delay: float = 2.0) -> int:
    for _ in range(attempts):
        out = runner(["gh", "run", "list", "-R", REPO, "--workflow", WORKFLOW, "--limit", "5",
                      "--json", "databaseId,createdAt,event"])
        run_id = pick_run(json.loads(out or "[]"), since)
        if run_id is not None:
            return run_id
        time.sleep(delay)
    raise SessionError("the dispatched session run did not appear")


def watch(run_id: int) -> None:
    """Stream the run until it ends; fail if it did not succeed."""
    log(f"run {run_id}: https://github.com/{REPO}/actions/runs/{run_id}")
    log("approve it in the environment 'infra' (GitHub notification or the run page)")
    result = subprocess.run(["gh", "run", "watch", str(run_id), "-R", REPO, "--exit-status",
                             "--interval", "10"], check=False)
    if result.returncode != 0:
        raise SessionError(f"run {run_id} did not succeed")


# ---------------------------------------------------------------- AWS (read only)


@dataclass
class Node:
    instance_id: str
    state: str
    launched: str


def aws(args: list[str], profile: str, runner=run) -> dict:
    out = runner(["aws", "--profile", profile, "--region", REGION, "--output", "json", *args])
    return json.loads(out or "{}")


def parse_nodes(data: dict) -> list[Node]:
    nodes = []
    for reservation in data.get("Reservations", []):
        for inst in reservation.get("Instances", []):
            state = inst.get("State", {}).get("Name", "")
            if state in LIVE_STATES:
                nodes.append(Node(inst["InstanceId"], state, inst.get("LaunchTime", "")))
    return sorted(nodes, key=lambda n: n.launched)


def nodes(profile: str, runner=run) -> list[Node]:
    data = aws(["ec2", "describe-instances", "--filters", f"Name=tag:Project,Values={PROJECT}"],
               profile, runner)
    return parse_nodes(data)


def ssm_online(instance_id: str, profile: str, runner=run) -> bool:
    data = aws(["ssm", "describe-instance-information",
                "--filters", f"Key=InstanceIds,Values={instance_id}"], profile, runner)
    info = data.get("InstanceInformationList", [])
    return bool(info) and info[0].get("PingStatus") == "Online"


def wait_started(profile: str, timeout: int, runner=run, delay: float = 10.0) -> Node:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        running = [n for n in nodes(profile, runner) if n.state == "running"]
        if running and ssm_online(running[-1].instance_id, profile, runner):
            return running[-1]
        time.sleep(delay)
    raise SessionError(f"no running node with an online SSM agent after {timeout} s")


def wait_stopped(profile: str, timeout: int, runner=run, delay: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not nodes(profile, runner):
            return
        time.sleep(delay)
    raise SessionError(f"a node of {PROJECT} still exists after {timeout} s")


# ---------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=["start", "stop", "status"])
    parser.add_argument("--profile", default=os.environ.get("AWS_PROFILE") or "default",
                        help="AWS CLI profile for the read-only checks")
    parser.add_argument("--timeout", type=int, default=900, help="seconds to wait for the node")
    parser.add_argument("--no-wait", action="store_true", help="dispatch and return")
    args = parser.parse_args(argv)

    try:
        if args.action == "status":
            found = nodes(args.profile)
            if not found:
                log("node: off")
            for n in found:
                online = n.state == "running" and ssm_online(n.instance_id, args.profile)
                log(f"node: {n.state}, launched {n.launched}, ssm {'online' if online else 'not online'}")
            return 0

        since = utc_now()
        dispatch(args.action)
        log(f"session {args.action} dispatched")
        if args.no_wait:
            return 0
        watch(find_run(since))
        if args.action == "start":
            node = wait_started(args.profile, args.timeout)
            log(f"node running and SSM online (launched {node.launched})")
        else:
            wait_stopped(args.profile, args.timeout)
            log("node gone")
        return 0
    except SessionError as err:
        log(f"error: {err}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
