"""restore-db and silent-stop: the arithmetic, the verdicts and the flows, without AWS.

Nothing here runs the AWS CLI, gh or a node: the SSM calls and the session are fakes (as in
test_drill.py), the step outputs are JSON-line fixtures.
"""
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

T0 = datetime(2027, 1, 10, 17, 55, 0, tzinfo=UTC)
ACCOUNT = "1234" + "5678" + "9012"
INSTANCE_A = "i-0123456789abcdef0"
INSTANCE_B = "i-0fedcba9876543210"
SUM = "9f3ac1d27be84e5a0c6d1f2e3b4a5968"
SUM_OTHER = "00c1d27be84e5a0c6d1f2e3b4a59689f"
KEY = "postgres/app/app-20270110T175932Z.sql.gz"
STEP_FIELDS = {
    "drill", "run", "fresh_node", "instance_changed", "backup_key", "backup_at", "rows_at_backup",
    "checksum_at_backup", "late_rows", "rows_before", "disaster_at", "restore_started_at", "verified_at",
    "rows_after", "checksum_after", "rows_lost", "approval_wait_seconds", "rpo_seconds", "rto_seconds",
    "verdict", "notes",
}
SILENT_FIELDS = {
    "drill", "run", "rule_present", "inject_at", "last_success_at", "detected", "pending_at", "firing_at",
    "detection_seconds_from_inject", "detection_seconds_from_last_success", "observation_window_seconds",
    "recovered_at", "resolved_at", "verdict",
}


def ts(sec: float) -> str:
    return drill.iso(T0 + timedelta(seconds=sec))


def iso_s(sec: float) -> str:
    return (T0 + timedelta(seconds=sec)).strftime("%Y-%m-%dT%H:%M:%SZ")


def line(event: str, at: float, **kv) -> str:
    return json.dumps({"ts": ts(at), "event": event, **{k: str(v) for k, v in kv.items()}})


def ev(*lines: str) -> list[dict]:
    return drill.parse_events("\n".join(lines))


def out(*lines: str) -> str:
    return "\n".join(lines) + "\n"


def clock_factory(step: float = 100.0):
    t = [0.0]

    def clock():
        t[0] += step
        return t[0]

    return clock


# ---------------------------------------------------------------- arithmetic and verdict


def fixture(**changes):
    """The events of a warm run: backup 17:59:32, disaster 18:02:11, verified 18:22:12."""
    steps = {
        "prepare": ev(line("prepared", 0, backup_key=KEY, backup_at="2027-01-10T17:59:32Z", rows=60,
                           max_id=60, checksum=SUM)),
        "inject": ev(line("injected", 0, late_rows=5, rows_before=65, max_id_before=65,
                          checksum_before=SUM_OTHER, disaster_at="2027-01-10T18:02:11Z")),
        "restore": ev(line("restored", 0, restore_started_at="2027-01-10T18:02:30.123Z", backup_key=KEY,
                           backup_at="2027-01-10T17:59:32Z", rows_after=60, max_id_after=60,
                           checksum_after=SUM, verified_at="2027-01-10T18:22:12.000Z")),
    }
    return steps | changes


def test_rpo_rto_and_loss_come_from_the_events():
    r = drill.build_restore_record(1, False, False, fixture())
    assert r["rpo_seconds"] == 159          # disaster_at - dump start in the key
    assert r["rto_seconds"] == 1201         # verified_at - disaster_at
    assert (r["rows_at_backup"], r["rows_before"], r["rows_after"], r["rows_lost"]) == (60, 65, 60, 5)
    assert r["late_rows"] == 5 and r["verdict"] == "pass"
    assert r["backup_key"] == KEY and r["checksum_at_backup"] == SUM == r["checksum_after"]
    assert set(r) == STEP_FIELDS            # the PLAN section 8 fields, no more


def test_rpo_is_measured_from_the_restored_backup_not_from_prepare():
    # A later backup (same content) was the newest before the disaster.
    later = "postgres/app/app-20270110T180000Z.sql.gz"
    steps = fixture(restore=ev(line("restored", 0, restore_started_at="2027-01-10T18:02:30Z", backup_key=later,
                                    backup_at="2027-01-10T18:00:00Z", rows_after=60, checksum_after=SUM,
                                    verified_at="2027-01-10T18:03:00Z")))
    r = drill.build_restore_record(2, False, False, steps)
    assert r["rpo_seconds"] == 131 and r["rto_seconds"] == 49 and r["verdict"] == "pass"


@pytest.mark.parametrize("after_sum,rows_after,verdict", [
    (SUM, 60, "pass"),
    (SUM_OTHER, 60, "fail"),   # the data is not the backup's
    (SUM, 65, "fail"),         # nothing lost: the late rows survived (a backup after them)
    (SUM, 59, "fail"),         # more lost than the late rows
])
def test_verdict(after_sum, rows_after, verdict):
    steps = fixture(restore=ev(line("restored", 0, backup_key=KEY, backup_at="2027-01-10T17:59:32Z",
                                    rows_after=rows_after, checksum_after=after_sum,
                                    verified_at="2027-01-10T18:22:12.000Z")))
    assert drill.build_restore_record(1, False, False, steps)["verdict"] == verdict


def test_failed_restore_is_a_failing_record_with_nulls():
    steps = fixture(restore=ev(line("error", 0, reason="restore.sh failed", rc=1)))
    r = drill.build_restore_record(1, False, False, steps)
    assert r["verdict"] == "fail"
    assert r["rows_after"] is None and r["rows_lost"] is None and r["rto_seconds"] is None
    assert r["rpo_seconds"] is None and r["disaster_at"] == "2027-01-10T18:02:11Z"


def test_approvals_and_instance_flags():
    r = drill.build_restore_record(3, True, True, fixture(), approval_wait=95.4, notes="n")
    assert (r["fresh_node"], r["instance_changed"], r["approval_wait_seconds"], r["notes"]) == (True, True, 95, "n")
    assert drill.build_restore_record(1, False, False, fixture())["approval_wait_seconds"] is None


def test_key_time():
    assert drill.key_time(KEY) == datetime(2027, 1, 10, 17, 59, 32, tzinfo=UTC)
    assert drill.key_time("postgres/pre-restore/x") is None and drill.key_time(None) is None


@pytest.mark.parametrize("text,seconds", [("30m", 1800), ("90s", 90), ("2h", 7200), ("45", 45)])
def test_window(text, seconds):
    assert drill.parse_window(text) == seconds


def test_bad_window():
    with pytest.raises(drill.DrillError):
        drill.parse_window("soon")


def pods(db="true", app="true"):
    return line("section", 0, name="pods", rc=0, text=(
        f"app app-6f8d9c7b5-x2k9p Running {app} 0\napp loadgen-5d4c Running true 0\n"
        f"db postgres-0 Running {db} 0\nkube-system coredns-1 Running true 0"))


def test_cluster_ready_needs_postgres_and_the_app():
    assert drill.cluster_ready(ev(pods()))
    assert not drill.cluster_ready(ev(pods(db="false")))
    assert not drill.cluster_ready(ev(pods(app="false")))
    assert not drill.cluster_ready(ev(line("section", 0, name="pods", rc=0, text="app app-1 Pending false 0")))


# ---------------------------------------------------------------- the restore-db flow


class FakeAws(drill.Aws):
    def __init__(self, restore_code=0, instances=(INSTANCE_A,), cluster_polls=2):
        super().__init__(runner=self._no_cli, sleep=self._sleep)
        self.calls, self.slept = [], []
        self.restore_code = restore_code
        self.instances = list(instances)
        self.cluster_polls = cluster_polls
        self.alerts_seq = []

    @staticmethod
    def _no_cli(cmd):
        raise AssertionError(f"unexpected CLI call {cmd}")

    def _sleep(self, s):
        self.slept.append(s)

    def instance(self):
        return self.instances.pop(0) if len(self.instances) > 1 else self.instances[0]

    def drill(self, instance, name, step, before=None, timeout=660):
        self.calls.append(("drill", name, step, before, instance))
        code = self.restore_code if step == "restore" else 0
        return drill.Invocation("Success" if code == 0 else "Failed", code, self.step_output(name, step, code))

    def step_output(self, name, step, code):
        if name == "restore-db":
            return restore_db_output(step, code)
        return silent_stop_output(self, step)

    def evidence(self, instance, profile, pod="none"):
        self.calls.append(("evidence", profile, instance))
        if profile == "alerts":
            seq = self.alerts_seq
            return drill.Invocation("Success", 0, seq.pop(0) if len(seq) > 1 else seq[0])
        if profile == "cluster":
            self.cluster_polls -= 1
            ready = self.cluster_polls <= 0
            # An account ID in the raw output: it must not reach the evidence.
            return drill.Invocation("Success", 0, out(
                line("section", 0, name="nodes", rc=0, text=f"node Ready account {ACCOUNT}"),
                pods(db="true" if ready else "false")))
        return drill.Invocation("Success", 0, out(line("section", 0, name="timer", rc=0, text="active")))


def restore_db_output(step, code):
    if step == "prepare":
        return out(line("prepared", 10, backup_key=KEY, backup_at="2027-01-10T17:59:32Z", rows=60, max_id=60,
                        checksum=SUM, inserted_rows=20))
    if step == "inject":
        return out(line("injected", 20, late_rows=5, rows_before=65, max_id_before=65, checksum_before=SUM_OTHER,
                        disaster_at="2027-01-10T18:02:11Z"))
    if step == "restore":
        if code:
            return out(line("error", 30, reason="restore.sh failed", rc=code))
        return out(line("restored", 40, restore_started_at="2027-01-10T18:02:30.000Z", backup_key=KEY,
                        backup_at="2027-01-10T17:59:32Z", rows_after=60, max_id_after=60, checksum_after=SUM,
                        verified_at="2027-01-10T18:22:12.000Z"))
    if step == "verify":
        return out(line("state", 50, matches_prepared="true"), line("health", 51, ok="true", leftovers="none"))
    return out(line("cleaned", 60, timer="active"))


def copy_expected(root: Path, name: str) -> None:
    d = root / "drills" / name
    d.mkdir(parents=True)
    (d / "expected.json").write_text((ROOT / "drills" / name / "expected.json").read_text(encoding="utf-8"),
                                     encoding="utf-8")


def test_warm_run_sequence_and_record(tmp_path):
    aws = FakeAws()
    r = drill.run_restore_db(aws, root=tmp_path, run=1, now=lambda: T0, clock=clock_factory())
    steps = [(c[2], c[3]) for c in aws.calls if c[0] == "drill"]
    assert steps == [("prepare", None), ("inject", None), ("restore", None), ("verify", None), ("cleanup", None)]
    assert aws.slept == []                  # run 1: inject right after prepare
    assert r["verdict"] == "pass" and r["fresh_node"] is False and r["instance_changed"] is False
    assert r["rpo_seconds"] == 159 and r["rto_seconds"] == 1201

    files = list((tmp_path / "results").glob("*.json"))
    assert [f.name for f in files] == ["20270110T175500Z-restore-db-run1.json"]
    written = json.loads(files[0].read_text(encoding="utf-8"))
    assert written == r and set(written) == STEP_FIELDS
    text = files[0].read_text(encoding="utf-8")
    assert INSTANCE_A not in text and ACCOUNT not in text and "i-0" not in text


def test_evidence_is_redacted_and_in_a_directory_named_like_the_record(tmp_path):
    drill.run_restore_db(FakeAws(), root=tmp_path, run=1, now=lambda: T0, clock=clock_factory())
    stem = "20270110T175500Z-restore-db-run1"
    raw = "".join(f.read_text() for f in (tmp_path / "results" / "raw" / stem).iterdir())
    assert ACCOUNT in raw
    evidence = tmp_path / "results" / "evidence" / stem
    names = sorted(f.name for f in evidence.iterdir())
    assert names == ["01-before-backup.jsonl", "02-before-cluster.jsonl", "03-prepare.jsonl", "04-inject.jsonl",
                     "05-restore.jsonl", "06-verify.jsonl", "07-cleanup.jsonl", "08-after-backup.jsonl",
                     "09-after-cluster.jsonl"]
    text = "".join(f.read_text() for f in evidence.iterdir())
    assert ACCOUNT not in text and "<account-id>" in text


def test_run_two_waits_four_minutes_before_the_disaster(tmp_path):
    aws = FakeAws()
    drill.run_restore_db(aws, root=tmp_path, run=2, now=lambda: T0, clock=clock_factory())
    assert aws.slept == [240]
    aws = FakeAws()
    drill.run_restore_db(aws, root=tmp_path, run=4, inject_delay=10, now=lambda: T0, clock=clock_factory())
    assert aws.slept == [10]


def test_fresh_node_restarts_the_session_and_passes_before(tmp_path):
    class Sessions:
        def __init__(self):
            self.log = []

        def stop(self):
            self.log.append("stop")
            return {"approval_wait_seconds": 40.0}

        def start(self):
            self.log.append("start")
            return {"approval_wait_seconds": 55.0}

    aws = FakeAws(instances=(INSTANCE_A, INSTANCE_B), cluster_polls=3)  # before, then not ready, then ready
    sessions = Sessions()
    r = drill.run_restore_db(aws, root=tmp_path, run=3, fresh_node=True, now=lambda: T0, sessions=sessions,
                             clock=clock_factory())
    assert sessions.log == ["stop", "start"]
    restore = next(c for c in aws.calls if c[:3] == ("drill", "restore-db", "restore"))
    assert restore[3] == "2027-01-10T18:02:11Z"           # Before = the stored disaster_at
    assert restore[4] == INSTANCE_B                       # on the new node
    inject_at = next(i for i, c in enumerate(aws.calls) if c[:3] == ("drill", "restore-db", "inject"))
    restore_at = aws.calls.index(restore)
    assert [c[1] for c in aws.calls[inject_at:restore_at] if c[0] == "evidence"] == ["cluster", "cluster"]
    assert r["fresh_node"] is True and r["instance_changed"] is True and r["approval_wait_seconds"] == 95
    assert "approvals 95 s" in r["notes"]
    stem = "20270110T175500Z-restore-db-run3"
    assert INSTANCE_B not in (tmp_path / "results" / f"{stem}.json").read_text(encoding="utf-8")


def test_failed_restore_still_verifies_cleans_up_and_records_a_fail(tmp_path):
    aws = FakeAws(restore_code=1)
    r = drill.run_restore_db(aws, root=tmp_path, run=1, now=lambda: T0, clock=clock_factory())
    assert [c[2] for c in aws.calls if c[0] == "drill"][-3:] == ["restore", "verify", "cleanup"]
    assert r["verdict"] == "fail" and r["rows_after"] is None


def test_a_failed_prepare_runs_cleanup_and_stops(tmp_path):
    class Broken(FakeAws):
        def drill(self, instance, name, step, before=None, timeout=660):
            self.calls.append(("drill", name, step, before, instance))
            return drill.Invocation("Failed", 1, out(line("error", 0, reason="no successful backup")))

    aws = Broken()
    with pytest.raises(drill.DrillError, match="prepare failed"):
        drill.run_restore_db(aws, root=tmp_path, run=1, now=lambda: T0, clock=clock_factory())
    assert [c[2] for c in aws.calls if c[0] == "drill"] == ["prepare", "cleanup"]
    assert not list((tmp_path / "results").glob("*.json"))


def test_a_run_number_is_not_used_twice(tmp_path):
    drill.run_restore_db(FakeAws(), root=tmp_path, run=1, now=lambda: T0, clock=clock_factory())
    with pytest.raises(drill.DrillError, match="choose another"):
        drill.run_restore_db(FakeAws(), root=tmp_path, run=1, now=lambda: T0 + timedelta(hours=1))
    assert drill.next_run_number(tmp_path / "results", "restore-db", None) == 2
    assert drill.next_run_number(tmp_path / "results", "silent-stop", None) == 1


def test_before_is_sent_only_when_given():
    sent = []

    class Capture(drill.Aws):
        def ssm(self, instance, document, params, timeout=660):
            sent.append((params, timeout))
            return drill.Invocation("Success", 0, "")

    aws = Capture(runner=lambda c: "")
    aws.drill("i-1", "restore-db", "restore", before="none")
    aws.drill("i-1", "restore-db", "restore", before="2027-01-10T18:02:11Z", timeout=960)
    aws.drill("i-1", "disk-full", "inject")
    assert sent == [({"Drill": "restore-db", "Step": "restore"}, 660),
                    ({"Drill": "restore-db", "Step": "restore", "Before": "2027-01-10T18:02:11Z"}, 960),
                    ({"Drill": "disk-full", "Step": "inject"}, 660)]


# ---------------------------------------------------------------- the silent-stop flow

ALERT = "BackupTooOld"
LAST = -200  # the last backup, 205 s before the timer stopped at +5 s


def silent_stop_output(aws, step):
    if step == "inject":
        return out(line("inject_start", 0, drill="silent-stop"),
                   line("injected", 5, drill="silent-stop", last_success_at=iso_s(LAST),
                        last_success_age_seconds=205, timer="inactive"))
    if step == "verify":
        aws.verifies = getattr(aws, "verifies", 0) + 1
        if aws.verifies == 1:
            return out(line("state", 900, rule_present=str(aws.rule_present).lower(), alert_state="firing",
                            metric_age_seconds=1100, timer="inactive"))
        return out(line("state", 960, timer="active"), line("health", 961, ok="true", leftovers="none"))
    return out(line("mitigated", 940, drill="silent-stop"), line("cleaned", 941, drill="silent-stop"))


def active_alert(state, since):
    return {"alert": ALERT, "state": state, "since": ts(since), "on": ""}


WATCHDOG = {"alert": "Watchdog", "state": "firing", "since": ts(-3600), "on": ""}


def alerts_out(rows, history=None):
    parts = [line("section", 0, name="active", rc=0, text="\n".join(json.dumps(r) for r in rows))]
    if history is not None:
        parts.append(line("section", 0, name="history", rc=0, text="\n".join(json.dumps(r) for r in history)))
    return out(*parts)


def silent_aws(rule_present):
    aws = FakeAws()
    aws.rule_present = rule_present
    if rule_present:
        aws.alerts_seq = [
            alerts_out([WATCHDOG]),                                        # before
            alerts_out([WATCHDOG, active_alert("firing", 720)]),           # poll-firing: pending at +720 s
            alerts_out([WATCHDOG, active_alert("firing", 720)]),           # poll-resolved 1
            alerts_out([WATCHDOG]),                                        # poll-resolved 2
            alerts_out([WATCHDOG], [{"alert": ALERT, "state": "firing", "intervals": [[ts(780), ts(930)]]}]),
        ]
    else:
        aws.alerts_seq = [alerts_out([WATCHDOG]), alerts_out([WATCHDOG], [])]
    return aws


def test_silent_stop_with_the_rule(tmp_path):
    copy_expected(tmp_path, "silent-stop")
    aws = silent_aws(True)
    r = drill.run_silent_stop(aws, root=tmp_path, run=2, window=1800, now=lambda: T0, clock=clock_factory())
    assert set(r) == SILENT_FIELDS
    assert r["rule_present"] is True and r["detected"] is True and r["verdict"] == "pass"
    assert r["inject_at"] == ts(5) and r["last_success_at"] == ts(LAST)
    assert r["pending_at"] == ts(720) and r["firing_at"] == ts(780)      # pending + for 1m
    assert r["detection_seconds_from_last_success"] == 980               # 780 - (-200)
    assert r["detection_seconds_from_inject"] == 775                     # 780 - 5
    assert r["recovered_at"] == ts(940) and r["resolved_at"] == ts(930)
    assert r["observation_window_seconds"] == 1800
    assert [c[2] for c in aws.calls if c[0] == "drill"] == ["inject", "verify", "cleanup", "verify"]
    assert (tmp_path / "results" / "20270110T175500Z-silent-stop-run2.json").exists()


def test_silent_stop_without_the_rule_records_the_miss(tmp_path):
    copy_expected(tmp_path, "silent-stop")
    aws = silent_aws(False)
    r = drill.run_silent_stop(aws, root=tmp_path, run=1, window=1800, now=lambda: T0, clock=clock_factory(100))
    assert r["rule_present"] is False and r["detected"] is False and r["verdict"] == "pass"
    assert r["pending_at"] is None and r["firing_at"] is None and r["resolved_at"] is None
    assert r["detection_seconds_from_inject"] is None and r["detection_seconds_from_last_success"] is None
    assert r["observation_window_seconds"] == 1800 and r["last_success_at"] == ts(LAST)
    polls = [c for c in aws.calls if c[:2] == ("evidence", "alerts")]
    assert 3 <= len(polls) <= 25                       # polled until the (fake) clock passed the window
    assert aws.slept and set(aws.slept) == {30}


def test_late_detection_fails(tmp_path):
    copy_expected(tmp_path, "silent-stop")
    aws = silent_aws(True)
    # pending at +800 s: firing at +860 s, 1060 s after the last success; the maximum is 1020 s
    aws.alerts_seq[1] = alerts_out([WATCHDOG, active_alert("firing", 800)])
    aws.alerts_seq[2] = alerts_out([WATCHDOG, active_alert("firing", 800)])
    r = drill.run_silent_stop(aws, root=tmp_path, run=2, now=lambda: T0, clock=clock_factory())
    assert r["detection_seconds_from_last_success"] == 1060 and r["verdict"] == "fail"


def test_silent_stop_starts_the_timer_again_when_the_run_breaks_after_inject(tmp_path):
    copy_expected(tmp_path, "silent-stop")
    aws = silent_aws(True)
    original = aws.evidence

    def evidence(instance, profile, pod="none"):
        # The "before" evidence works, the one taken while the timer is stopped fails.
        if profile == "backup" and any(c[:2] == ("drill", "silent-stop") for c in aws.calls):
            raise drill.DrillError("SSM unavailable")
        return original(instance, profile, pod)

    aws.evidence = evidence
    with pytest.raises(drill.DrillError, match="SSM unavailable"):
        drill.run_silent_stop(aws, root=tmp_path, run=1, now=lambda: T0, clock=clock_factory())
    steps = [c[2] for c in aws.calls if c[0] == "drill"]
    assert steps == ["inject", "cleanup"]


def test_silent_stop_stops_when_the_alert_is_already_active(tmp_path):
    copy_expected(tmp_path, "silent-stop")
    aws = silent_aws(True)
    aws.alerts_seq = [alerts_out([WATCHDOG, active_alert("firing", -500)])]
    with pytest.raises(drill.DrillError, match="already active: BackupTooOld"):
        drill.run_silent_stop(aws, root=tmp_path, run=1, now=lambda: T0)
    assert not [c for c in aws.calls if c[0] == "drill"]


# ---------------------------------------------------------------- the files in git


def test_expected_json_of_the_new_drills():
    silent = json.loads((ROOT / "drills" / "silent-stop" / "expected.json").read_text(encoding="utf-8"))
    assert silent["alerts"] == [ALERT] and silent["detect_from"] == "last_success"
    # 900 s threshold + for 1m + up to 30 s evaluation lag: about 990 s, window 960 s to 1020 s.
    assert silent["detection_seconds"] == {"expected": 990, "max": 1020}
    assert "about 990 s" in silent["hypothesis"] and "for: 1m" in silent["hypothesis"]
    assert "2m" not in silent["hypothesis"] and "1020 s after" not in silent["hypothesis"]
    restore = json.loads((ROOT / "drills" / "restore-db" / "expected.json").read_text(encoding="utf-8"))
    assert restore["alerts"] == [] and restore["late_rows"] == drill.LATE_ROWS
    assert restore["targets"]["rpo_seconds"] == 300


@pytest.mark.parametrize("name,steps", [
    ("restore-db", ["prepare", "inject", "restore", "verify", "cleanup"]),
    ("silent-stop", ["inject", "verify", "cleanup"]),
])
def test_drill_files_exist(name, steps):
    for s in steps:
        assert (ROOT / "drills" / name / f"{s}.sh").is_file()
    assert (ROOT / "drills" / name / "README.md").is_file()


def test_drill_sh_accepts_the_new_values_only_in_the_document_too():
    sh = (ROOT / "node" / "drill.sh").read_text(encoding="utf-8")
    assert "restore-db | silent-stop" in sh and "prepare | inject | restore | verify | cleanup" in sh
    assert re.search(r"\^\(none\|\[0-9\]\{4\}-\[0-9\]\{2\}-\[0-9\]\{2\}T", sh)
