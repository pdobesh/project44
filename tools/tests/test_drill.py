import importlib.util
import json
import re
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1]
ROOT = TOOLS.parent
_spec = importlib.util.spec_from_file_location("drill", TOOLS / "drill.py")
drill = importlib.util.module_from_spec(_spec)
sys.modules["drill"] = drill  # dataclasses look the module up while it loads
_spec.loader.exec_module(drill)

T0 = datetime(2026, 12, 17, 9, 0, 0, tzinfo=UTC)
ACCOUNT = "1234" + "5678" + "9012"


def ts(sec: float) -> str:
    return drill.iso(T0 + timedelta(seconds=sec))


def line(event: str, at: float, **kv) -> str:
    return json.dumps({"ts": ts(at), "event": event, **{k: str(v) for k, v in kv.items()}})


def section(name: str, at: float, rows: list[dict]) -> str:
    return line("section", at, name=name, rc=0, text="\n".join(json.dumps(r) for r in rows))


def alerts_out(at: float, active: list[dict], history: list[dict] | None = None) -> str:
    out = [line("start", at, profile="alerts", pod="none"), section("active", at, active)]
    if history is not None:
        out.append(section("history", at, history))
    return "\n".join(out + [line("end", at, profile="alerts")]) + "\n"


WATCHDOG = {"alert": "Watchdog", "state": "firing", "since": ts(-3600), "on": ""}
A = "DrillFilesystemAlmostFull"


def pending(at):
    return {"alert": A, "state": "pending", "since": ts(at), "on": "mountpoint=/var/lib/rl-drill"}


def firing(at):
    return {"alert": A, "state": "firing", "since": ts(at), "on": "mountpoint=/var/lib/rl-drill"}


class FakeAws(drill.Aws):
    """Scripted SSM answers for one disk-full run: pending at +20 s, firing from +80 s."""

    def __init__(self, alerts_seq=None, inject_code=0):
        super().__init__(runner=self._no_cli, sleep=lambda _: None)
        self.calls = []
        self.inject_code = inject_code
        self.alerts_seq = list(alerts_seq or [
            alerts_out(-10, [WATCHDOG]),                      # before
            alerts_out(30, [WATCHDOG, pending(20)]),          # poll-firing 1
            alerts_out(90, [WATCHDOG, firing(20)]),           # poll-firing 2
            alerts_out(160, [WATCHDOG, firing(20)]),          # poll-resolved 1
            alerts_out(175, [WATCHDOG]),                      # poll-resolved 2
            alerts_out(180, [WATCHDOG], [                     # after, with history
                {"alert": A, "state": "pending", "intervals": [[ts(20), ts(70)]]},
                {"alert": A, "state": "firing", "intervals": [[ts(80), ts(170)]]},
                {"alert": "Watchdog", "state": "firing", "intervals": [[ts(-1800), ts(180)]]},
            ]),
        ])

    @staticmethod
    def _no_cli(cmd):
        raise AssertionError(f"unexpected CLI call {cmd}")

    def instance(self):
        return "i-0123456789abcdef0"

    def drill(self, instance, name, step):
        self.calls.append(("drill", name, step))
        if step == "inject":
            out = [line("start", 0, drill=name, step=step),
                   line("inject_start", 0, drill=name),
                   line("injected", 5, drill=name, avail_pct=3)]
            if self.inject_code:
                out = [line("error", 1, reason="less than 3 GiB free on /")]
            return drill.Invocation("Success" if not self.inject_code else "Failed", self.inject_code,
                                    "\n".join(out) + "\n")
        if step == "cleanup":
            return drill.Invocation("Success", 0, "\n".join([
                line("mitigated", 150, drill=name, avail_pct=98),
                line("cleaned", 151, drill=name)]) + "\n")
        return drill.Invocation("Success", 0, "\n".join([
            line("state", 152, drill=name, injected="false"),
            line("health", 153, ok="true", leftovers="none")]) + "\n")

    def evidence(self, instance, profile, pod="none"):
        self.calls.append(("evidence", profile))
        if profile == "alerts":
            return drill.Invocation("Success", 0, self.alerts_seq.pop(0))
        # An account ID in the raw output: it must not reach the evidence or the result.
        return drill.Invocation("Success", 0, line("section", 0, name="nodes", rc=0,
                                                   text=f"node Ready account {ACCOUNT}") + "\n")


def copy_expected(root: Path, name: str = "disk-full") -> None:
    d = root / "drills" / name
    d.mkdir(parents=True)
    d.joinpath("expected.json").write_text(
        (ROOT / "drills" / name / "expected.json").read_text(encoding="utf-8"), encoding="utf-8")


def test_run_records_alert_times_from_prometheus(tmp_path):
    copy_expected(tmp_path)
    aws = FakeAws()
    result = drill.run_drill(aws, "disk-full", root=tmp_path, now=lambda: T0)
    assert result["run"] == "2026-12-17-disk-full-1"
    a = result["alerts"][A]
    assert a["pending"] == ts(20)
    assert a["firing"] == ts(80)          # activeAt + for 1m
    assert a["resolved"] == ts(170)       # end of the firing interval
    assert a["seconds"] == {"inject_to_firing": 75.0, "firing_to_mitigated": 70.0,
                            "mitigated_to_resolved": 20.0}
    assert result["within_max"] == {"detection": True, "resolve": True}
    assert result["health_after_cleanup"] is True
    assert result["detected"] and result["resolved_in_time"]
    steps = [c[2] for c in aws.calls if c[0] == "drill"]
    assert steps == ["inject", "cleanup", "verify"]

    written = json.loads((tmp_path / "results" / "2026-12-17-disk-full-1.json").read_text())
    assert written["alerts"] == result["alerts"]


def test_evidence_is_redacted_and_raw_stays_apart(tmp_path):
    copy_expected(tmp_path)
    drill.run_drill(FakeAws(), "disk-full", root=tmp_path, now=lambda: T0)
    run = "2026-12-17-disk-full-1"
    raw = "".join(f.read_text() for f in (tmp_path / "results" / "raw" / run).iterdir())
    assert ACCOUNT in raw
    evidence = tmp_path / "results" / "evidence" / run
    names = sorted(f.name for f in evidence.iterdir())
    assert "03-inject.jsonl" in names and "poll-firing.jsonl" in names
    text = "".join(f.read_text() for f in evidence.iterdir())
    assert ACCOUNT not in text and "<account-id>" in text
    assert ACCOUNT not in (tmp_path / "results" / f"{run}.json").read_text()


def test_run_stops_when_an_expected_alert_is_already_active(tmp_path):
    copy_expected(tmp_path)
    aws = FakeAws(alerts_seq=[alerts_out(-10, [WATCHDOG, firing(-200)])])
    with pytest.raises(drill.DrillError, match="already active: DrillFilesystemAlmostFull"):
        drill.run_drill(aws, "disk-full", root=tmp_path, now=lambda: T0)
    assert not [c for c in aws.calls if c[0] == "drill"]


def test_failed_inject_runs_cleanup(tmp_path):
    copy_expected(tmp_path)
    aws = FakeAws(inject_code=1)
    with pytest.raises(drill.DrillError, match="inject failed"):
        drill.run_drill(aws, "disk-full", root=tmp_path, now=lambda: T0)
    assert [c[2] for c in aws.calls if c[0] == "drill"] == ["inject", "cleanup"]


def test_detection_over_the_maximum_is_reported(tmp_path):
    copy_expected(tmp_path)
    late = 200  # pending at +200 s: firing at +260 s, max is 180 s after inject
    aws = FakeAws(alerts_seq=[
        alerts_out(-10, [WATCHDOG]),
        alerts_out(270, [WATCHDOG, firing(late)]),
        alerts_out(300, [WATCHDOG]),
        alerts_out(310, [WATCHDOG], [{"alert": A, "state": "firing", "intervals": [[ts(260), ts(170 + 140)]]}]),
    ])
    result = drill.run_drill(aws, "disk-full", root=tmp_path, now=lambda: T0)
    assert result["alerts"][A]["seconds"]["inject_to_firing"] == 255.0
    assert result["within_max"]["detection"] is False


def test_next_run_id_counts_per_drill(tmp_path):
    (tmp_path / "2026-12-16-disk-full-1.json").write_text("{}")
    (tmp_path / "2026-12-17-disk-full-2.json").write_text("{}")
    (tmp_path / "2026-12-17-oom-kill-1.json").write_text("{}")
    assert drill.next_run_id(tmp_path, "disk-full", "2026-12-18", None) == "2026-12-18-disk-full-3"
    assert drill.next_run_id(tmp_path, "oom-kill", "2026-12-18", None) == "2026-12-18-oom-kill-2"
    assert drill.next_run_id(tmp_path, "bad-release", "2026-12-18", 5) == "2026-12-18-bad-release-5"


def test_every_rule_waits_for_one_minute():
    rules = (ROOT / "deploy" / "alerts" / "rules.yaml").read_text(encoding="utf-8")
    names = re.findall(r"- alert: (\w+)", rules)
    waits = re.findall(r"^\s+for: (\S+)$", rules, flags=re.M)
    assert names and waits == ["1m"] * len(names) and drill.FOR_SECONDS == 60
    for d in drill.DRILLS:
        expected = json.loads((ROOT / "drills" / d / "expected.json").read_text(encoding="utf-8"))
        assert set(expected["alerts"]) <= set(names)


def test_ssm_waits_for_the_invocation(monkeypatch):
    calls = []
    answers = iter([
        json.dumps({"Command": {"CommandId": "c-1"}}),
        drill.DrillError("aws ssm failed: InvocationDoesNotExist"),
        json.dumps({"Status": "InProgress"}),
        json.dumps({"Status": "Success", "ResponseCode": 0, "StandardOutputContent": line("end", 1) + "\n"}),
    ])

    def runner(cmd):
        calls.append(cmd)
        a = next(answers)
        if isinstance(a, Exception):
            raise a
        return a

    aws = drill.Aws(profile="p", region="r", runner=runner, sleep=lambda _: None)
    inv = aws.drill("i-1", "oom-kill", "verify")
    assert inv.code == 0 and inv.events[0]["event"] == "end"
    send = calls[0]
    assert send[:3] == ["aws", "ssm", "send-command"]
    assert json.loads(send[send.index("--parameters") + 1]) == {"Drill": ["oom-kill"], "Step": ["verify"]}
    assert send[send.index("--document-name") + 1] == "project44-rl-drill"
    assert all(c[c.index("--profile") + 1] == "p" for c in calls)


def test_cli_errors_are_redacted():
    with pytest.raises(drill.DrillError) as err:
        drill.run([sys.executable, "-c",
                   f"import sys; sys.stderr.write('AccessDenied arn:aws:iam::{ACCOUNT}:user/x'); sys.exit(254)"])
    assert ACCOUNT not in str(err.value) and "<arn>" in str(err.value)


def test_check_denied(capsys):
    class Denied(FakeAws):
        def ssm(self, instance, document, params, timeout=660):
            assert document == "AWS-RunShellScript"
            raise drill.DrillError("aws ssm failed: An error occurred (AccessDeniedException)")

    assert drill.main(["check-denied"], aws=Denied()) == 0
    assert "denied, as it must be" in capsys.readouterr().out


def test_evidence_command_prints_redacted(capsys):
    assert drill.main(["evidence", "cluster"], aws=FakeAws()) == 0
    out = capsys.readouterr().out
    assert ACCOUNT not in out and "<account-id>" in out


@pytest.mark.parametrize("argv", [
    ["evidence", "cluster"],
    ["evidence", "pod", "--pod", "app-1"],
    ["--profile", "mine", "evidence", "alerts"],
    ["check-denied"],
])
def test_aws_profile_is_never_taken_from_the_subcommand(monkeypatch, argv):
    """The AWS CLI profile comes from --profile only, not from the evidence profile."""
    seen = []

    class Recording(FakeAws):
        def __init__(self, profile, region):
            super().__init__()
            seen.append(profile)

        def ssm(self, instance, document, params, timeout=660):
            raise drill.DrillError("AccessDeniedException")

    monkeypatch.setattr(drill, "Aws", Recording)
    drill.main(argv)
    assert seen == ["mine" if "mine" in argv else drill.PROFILE]


def test_missing_cli_is_a_clear_error():
    with pytest.raises(drill.DrillError, match="not found on PATH"):
        drill.run(["no-such-cli-rl-test", "x"])
