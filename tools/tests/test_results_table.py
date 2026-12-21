import importlib.util
import json
import sys
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "results_table", Path(__file__).resolve().parents[1] / "results_table.py"
)
rt = importlib.util.module_from_spec(_spec)
sys.modules["results_table"] = rt
_spec.loader.exec_module(rt)

README = f"# x\n\n## Results\n\n{rt.BEGIN}\nold\n{rt.END}\n\nafter\n"


def result(run: str, drill: str, alerts: dict, within=True, healthy=True) -> dict:
    return {
        "schema": 1, "run": run, "drill": drill,
        "t_inject": "2026-12-17T09:00:05.000Z", "t_mitigated": "2026-12-17T09:02:30.000Z",
        "alerts": {a: {"pending": None, "firing": None, "resolved": None,
                       "seconds": dict(zip(rt.INTERVALS, s))} for a, s in alerts.items()},
        "expected": {}, "within_max": {"detection": within, "resolve": True},
        "health_after_cleanup": healthy, "evidence": f"results/evidence/{run}/",
    }


def setup(tmp_path, runs):
    (tmp_path / "README.md").write_text(README, encoding="utf-8")
    res = tmp_path / "results"
    res.mkdir()
    for r in runs:
        (res / f"{r['run']}.json").write_text(json.dumps(r), encoding="utf-8")
    return tmp_path


def test_table_has_median_and_range_per_drill_and_alert(tmp_path):
    root = setup(tmp_path, [
        result("2026-12-17-disk-full-1", "disk-full", {"DrillFilesystemAlmostFull": (90, 60, 20)}),
        result("2026-12-17-disk-full-2", "disk-full", {"DrillFilesystemAlmostFull": (110, 70, 30)}),
        result("2026-12-17-disk-full-3", "disk-full", {"DrillFilesystemAlmostFull": (100, 80, None)},
               within=False),
        result("2026-12-17-bad-release-1", "bad-release", {"TargetDown": (95, 40, 30),
                                                            "AppHighErrorRate": (120, 15, 60)},
               healthy=False),
    ])
    assert rt.main([], root=root) == 0
    text = (root / "README.md").read_text(encoding="utf-8")
    assert "old" not in text and text.endswith(f"{rt.END}\n\nafter\n")
    assert ("| disk-full | `DrillFilesystemAlmostFull` | 3 | 100 (90–110) | 70 (60–80) | 25 (20–30) "
            "| 2/3 | 3/3 |") in text
    assert "| bad-release | `AppHighErrorRate` | 1 | 120 (120–120) | 15 (15–15) | 60 (60–60) | 1/1 | 0/1 |" in text
    assert text.index("bad-release") < text.index("disk-full")
    assert rt.main(["--check"], root=root) == 0


def test_check_fails_when_out_of_date(tmp_path):
    root = setup(tmp_path, [])
    assert rt.main(["--check"], root=root) == 1
    assert rt.main([], root=root) == 0
    assert "| – | – | 0 |" in (root / "README.md").read_text(encoding="utf-8")
    assert rt.main(["--check"], root=root) == 0


@pytest.mark.parametrize("broken", [
    {"schema": 2},
    {"run": "another-name"},
    {"alerts": {"X": {"seconds": {"inject_to_firing": 1}}}},
])
def test_bad_result_files_are_refused(tmp_path, broken):
    r = result("2026-12-17-oom-kill-1", "oom-kill", {"AppPodRestarting": (100, 200, 300)}) | broken
    root = setup(tmp_path, [])
    (root / "results" / "2026-12-17-oom-kill-1.json").write_text(json.dumps(r), encoding="utf-8")
    assert rt.main(["--check"], root=root) == 1


def test_missing_markers_are_an_error(tmp_path):
    (tmp_path / "README.md").write_text("# no markers\n", encoding="utf-8")
    (tmp_path / "results").mkdir()
    assert rt.main([], root=tmp_path) == 1


# ---- disaster recovery table (Brief 4) -------------------------------------------------

README_DR = f"{README}\n{rt.DR_BEGIN}\nold dr\n{rt.DR_END}\n\nend\n"


def restore_record(n, **over):
    r = {"drill": "restore-db", "run": n, "fresh_node": n == 3, "instance_changed": n == 3,
         "backup_at": "2027-01-10T17:59:32Z", "disaster_at": "2027-01-10T18:02:11Z",
         "verified_at": "2027-01-10T18:12:00Z", "late_rows": 5, "rows_lost": 5,
         "rpo_seconds": 159, "rto_seconds": 589, "verdict": "pass"}
    return r | over


def silent_record(n, detected, **over):
    r = {"drill": "silent-stop", "run": n, "rule_present": n == 2, "inject_at": "x",
         "last_success_at": "y", "detected": detected,
         "detection_seconds_from_inject": 400 if detected else None,
         "detection_seconds_from_last_success": 1000 if detected else None,
         "observation_window_seconds": 1800, "verdict": "pass"}
    return r | over


def setup_dr(tmp_path, records):
    (tmp_path / "README.md").write_text(README_DR, encoding="utf-8")
    res = tmp_path / "results"
    res.mkdir()
    for name, r in records.items():
        (res / f"{name}.json").write_text(json.dumps(r), encoding="utf-8")
    return tmp_path


def dr_text(root):
    return (root / "README.md").read_text(encoding="utf-8")


def test_dr_table_without_results_says_not_measured_yet(tmp_path):
    root = setup_dr(tmp_path, {})
    assert rt.main([], root=root) == 0
    text = dr_text(root)
    assert "old dr" not in text and text.endswith(f"{rt.DR_END}\n\nend\n")
    dr = text.split(rt.DR_BEGIN)[1].split(rt.DR_END)[0]
    restore_rows = [l for l in dr.splitlines() if l.startswith("| ") and "restore" not in l
                    and l.split("|")[1].strip() in {"1", "2", "3", "4", "5"}]
    assert len(restore_rows) == 7  # five restore-db runs and two silent-stop runs
    assert all(rt.NOT_YET in l for l in restore_rows)
    assert not any(ch.isdigit() for l in restore_rows for ch in l.split("|", 3)[3])
    assert rt.main(["--check"], root=root) == 0


def test_dr_table_shows_measured_runs_and_keeps_the_rest_unmeasured(tmp_path):
    root = setup_dr(tmp_path, {
        "20270110T181200Z-restore-db-run1": restore_record(1, rpo_seconds=12, rto_seconds=301),
        "20270110T190000Z-silent-stop-run1": silent_record(1, False),
        "20270110T200000Z-silent-stop-run2": silent_record(2, True),
    })
    assert rt.main([], root=root) == 0
    text = dr_text(root)
    assert "| 1 | warm node, inject right after prepare | no | 12 | 301 | 5 / 5 | pass |" in text
    assert f"| 2 | warm node, inject 4 minutes after the backup | {rt.NOT_YET} |" in text
    assert "| 1 | with the rule (a run without it was not made) | no | none within 1800 s |" in text
    assert "| 2 | with the rule, repeated | yes | 1000 | 400 | pass |" in text
    assert rt.main(["--check"], root=root) == 0


def test_newest_file_of_a_run_wins_and_extra_runs_get_a_row(tmp_path):
    root = setup_dr(tmp_path, {
        "20270110T181200Z-restore-db-run1": restore_record(1, rpo_seconds=1),
        "20270111T181200Z-restore-db-run1": restore_record(1, rpo_seconds=2),
        "20270112T181200Z-restore-db-run6": restore_record(6, verdict="fail"),
    })
    assert rt.main([], root=root) == 0
    text = dr_text(root)
    assert "| 1 | warm node, inject right after prepare | no | 2 |" in text
    assert "| 6 | extra run | no |" in text and "| fail |" in text


def test_a_failed_run_with_null_values_shows_dashes(tmp_path):
    root = setup_dr(tmp_path, {"20270112T181200Z-restore-db-run3": restore_record(
        3, fresh_node=True, rpo_seconds=None, rto_seconds=None, rows_lost=None, verdict="fail")})
    assert rt.main([], root=root) == 0
    assert "| 3 | fresh node (session stopped and started) | yes | – | – | – / 5 | fail |" in dr_text(root)
    assert rt.main(["--check"], root=root) == 0


def test_dr_records_do_not_break_the_brief_3_table(tmp_path):
    root = setup_dr(tmp_path, {"20270110T181200Z-restore-db-run1": restore_record(1)})
    assert rt.main([], root=root) == 0
    assert "| – | – | 0 |" in dr_text(root)


@pytest.mark.parametrize("name, record", [
    ("20270110T181200Z-restore-db-run1", {"run": 2}),
    ("20270110T181200Z-restore-db-run1", {"drill": "silent-stop"}),
    ("20270110T181200Z-restore-db-run1", {"verdict": "maybe"}),
    ("20270110T181200Z-restore-db-run1", {"rto_seconds": "fast"}),
])
def test_bad_dr_records_are_refused(tmp_path, name, record):
    root = setup_dr(tmp_path, {name: restore_record(1) | record})
    assert rt.main(["--check"], root=root) == 1


def test_dr_record_with_a_missing_field_is_refused(tmp_path):
    r = restore_record(1)
    del r["rpo_seconds"]
    root = setup_dr(tmp_path, {"20270110T181200Z-restore-db-run1": r})
    assert rt.main(["--check"], root=root) == 1


def test_a_half_dr_block_is_an_error(tmp_path):
    (tmp_path / "README.md").write_text(f"{README}\n{rt.DR_BEGIN}\nno end\n", encoding="utf-8")
    (tmp_path / "results").mkdir()
    assert rt.main([], root=tmp_path) == 1


def test_the_real_readme_has_both_blocks():
    readme = (Path(__file__).resolve().parents[2] / "README.md").read_text(encoding="utf-8")
    for marker in (rt.BEGIN, rt.END, rt.DR_BEGIN, rt.DR_END):
        assert marker in readme
