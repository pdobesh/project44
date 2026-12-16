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
