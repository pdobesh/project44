import importlib.util
import json
import sys
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "session", Path(__file__).resolve().parent.parent / "session.py"
)
session = importlib.util.module_from_spec(_spec)
sys.modules["session"] = session
_spec.loader.exec_module(session)


def instances(*items):
    return {"Reservations": [{"Instances": [
        {"InstanceId": iid, "State": {"Name": state}, "LaunchTime": launched}
        for iid, state, launched in items
    ]}]}


def test_pick_run_takes_newest_dispatch_after_since():
    runs = [
        {"databaseId": 1, "createdAt": "2026-12-15T10:00:00Z", "event": "workflow_dispatch"},
        {"databaseId": 2, "createdAt": "2026-12-15T10:05:00Z", "event": "workflow_dispatch"},
        {"databaseId": 3, "createdAt": "2026-12-15T10:06:00Z", "event": "schedule"},
    ]
    assert session.pick_run(runs, "2026-12-15T10:01:00Z") == 2


def test_pick_run_ignores_older_runs():
    runs = [{"databaseId": 1, "createdAt": "2026-12-15T09:59:59Z", "event": "workflow_dispatch"}]
    assert session.pick_run(runs, "2026-12-15T10:00:00Z") is None


def test_parse_nodes_skips_terminated_and_sorts_by_launch():
    data = instances(
        ("i-b", "running", "2026-12-15T10:05:00Z"),
        ("i-old", "terminated", "2026-12-14T10:00:00Z"),
        ("i-a", "pending", "2026-12-15T10:00:00Z"),
    )
    assert [n.instance_id for n in session.parse_nodes(data)] == ["i-a", "i-b"]


def test_dispatch_passes_action_on_main():
    calls = []
    session.dispatch("start", runner=lambda cmd: calls.append(cmd) or "")
    assert calls == [["gh", "workflow", "run", "session.yml", "-R", session.REPO,
                      "--ref", "main", "-f", "action=start"]]


def test_aws_calls_use_profile_and_region():
    calls = []

    def runner(cmd):
        calls.append(cmd)
        return json.dumps(instances())

    session.nodes("default", runner=runner)
    assert calls[0][:7] == ["aws", "--profile", "default", "--region", session.REGION,
                            "--output", "json"]
    assert f"Name=tag:Project,Values={session.PROJECT}" in calls[0]


def test_wait_started_needs_running_and_ssm_online(monkeypatch):
    monkeypatch.setattr(session.time, "sleep", lambda _: None)
    answers = iter([
        instances(("i-1", "pending", "t1")),
        instances(("i-1", "running", "t1")),
        {"InstanceInformationList": [{"PingStatus": "ConnectionLost"}]},
        instances(("i-1", "running", "t1")),
        {"InstanceInformationList": [{"PingStatus": "Online"}]},
    ])
    node = session.wait_started("default", timeout=60, runner=lambda cmd: json.dumps(next(answers)))
    assert node.instance_id == "i-1"


def test_wait_stopped_times_out(monkeypatch):
    monkeypatch.setattr(session.time, "sleep", lambda _: None)
    clock = iter([0.0, 0.0, 5.0, 11.0])
    monkeypatch.setattr(session.time, "monotonic", lambda: next(clock))
    with pytest.raises(session.SessionError):
        session.wait_stopped("default", timeout=10,
                             runner=lambda cmd: json.dumps(instances(("i-1", "running", "t1"))))


def test_runner_error_becomes_session_error():
    with pytest.raises(session.SessionError):
        session.run([sys.executable, "-c", "import sys; sys.exit(3)"])
