#!/usr/bin/env python3
"""Rewrite the drill results table in README.md from results/*.json.

Usage:
    python tools/results_table.py           # rewrite the table between the markers
    python tools/results_table.py --check   # exit 1 if README.md is not up to date,
                                            # or a result file does not match the schema

One row per drill and alert, for each interval (seconds): median, min–max, number of
runs; and how many runs stayed within the maxima of the drill's expected.json.

Brief 4 adds a second table, between the markers DR_BEGIN and DR_END, for the disaster
recovery drills: one row per planned run of `restore-db` (3) and `silent-stop` (2), read
from `results/<UTC time>-<drill>-run<N>.json` (PLAN.md section 8). A run without a file
shows `not measured yet` in every measured cell; nothing is ever filled in by hand. The
block is optional: a README without these markers only gets the first table.

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BEGIN = "<!-- results:begin (tools/results_table.py) -->"
END = "<!-- results:end -->"
DR_BEGIN = "<!-- dr-results:begin (tools/results_table.py) -->"
DR_END = "<!-- dr-results:end -->"
NOT_YET = "not measured yet"
DR_NAME = re.compile(r"^\d{8}T\d{6}Z-(restore-db|silent-stop)-run(\d+)$")
# The planned runs (PLAN.md Phases 6 and 7); more runs than planned get an extra row.
DR_PLAN = {
    "restore-db": {1: "warm node, inject right after prepare",
                   2: "warm node, inject 4 minutes after the backup",
                   3: "fresh node (session stopped and started)",
                   4: "fresh node again, before the fix was merged (same failure as run 3)",
                   5: "fresh node after the fix (bootstrap wait)"},
    "silent-stop": {1: "with the rule (a run without it was not made)",
                    2: "with the rule, repeated"},
}
DR_REQUIRED = {
    "restore-db": {"fresh_node", "instance_changed", "backup_at", "disaster_at", "verified_at",
                   "rows_lost", "late_rows", "rpo_seconds", "rto_seconds", "verdict"},
    "silent-stop": {"rule_present", "inject_at", "last_success_at", "detected",
                    "detection_seconds_from_inject", "detection_seconds_from_last_success",
                    "observation_window_seconds", "verdict"},
}
INTERVALS = ("inject_to_firing", "firing_to_mitigated", "mitigated_to_resolved")
REQUIRED = {"schema", "run", "drill", "t_inject", "t_mitigated", "alerts", "expected",
            "within_max", "health_after_cleanup", "evidence"}


class ResultError(Exception):
    pass


def load(results: Path) -> list[dict]:
    runs = []
    for f in sorted(results.glob("*.json")):
        if DR_NAME.match(f.stem):
            continue  # disaster recovery records: load_dr
        data = json.loads(f.read_text(encoding="utf-8"))
        missing = REQUIRED - data.keys()
        if missing or data.get("schema") != 1 or data.get("run") != f.stem:
            raise ResultError(f"{f.name}: not a schema 1 result (missing {sorted(missing)})")
        for alert, a in data["alerts"].items():
            if set(a.get("seconds", {})) != set(INTERVALS):
                raise ResultError(f"{f.name}: {alert} has no seconds for {', '.join(INTERVALS)}")
        runs.append(data)
    return runs


def load_dr(results: Path) -> dict[tuple[str, int], dict]:
    """Disaster recovery records by (drill, run); the newest file of a run wins."""
    found: dict[tuple[str, int], dict] = {}
    for f in sorted(results.glob("*.json")):
        m = DR_NAME.match(f.stem)
        if not m:
            continue
        data = json.loads(f.read_text(encoding="utf-8"))
        drill, run = m.group(1), int(m.group(2))
        missing = DR_REQUIRED[drill] - data.keys()
        if missing or data.get("drill") != drill or data.get("run") != run \
                or data.get("verdict") not in ("pass", "fail"):
            raise ResultError(f"{f.name}: not a {drill} record of run {run} (missing {sorted(missing)})")
        found[(drill, run)] = data
    return found


def num(value) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ResultError(f"not a number: {value!r}")
    return str(int(value)) if float(value).is_integer() else f"{value:.1f}"


def dr_num(value) -> str:
    """A measured value of a DR record; a failed step leaves it null: shown as a dash."""
    return "–" if value is None else num(value)


def yes_no(value) -> str:
    return "yes" if value else "no"


def dr_rows(drill: str, found: dict[tuple[str, int], dict]) -> list[tuple[int, str, dict | None]]:
    plan = DR_PLAN[drill]
    runs = sorted(set(plan) | {run for d, run in found if d == drill})
    return [(n, plan.get(n, "extra run"), found.get((drill, n))) for n in runs]


def dr_table(found: dict[tuple[str, int], dict]) -> str:
    out = ["**`restore-db`** (seconds)", "",
           "| Run | Setup | Fresh node | RPO | RTO | Rows lost / late rows | Verdict |",
           "|---|---|---|---|---|---|---|"]
    for n, setup, r in dr_rows("restore-db", found):
        if r is None:
            out.append(f"| {n} | {setup} | {NOT_YET} | {NOT_YET} | {NOT_YET} | {NOT_YET} | {NOT_YET} |")
        else:
            out.append(f"| {n} | {setup} | {yes_no(r['fresh_node'])} | {dr_num(r['rpo_seconds'])} "
                       f"| {dr_num(r['rto_seconds'])} | {dr_num(r['rows_lost'])} / {dr_num(r['late_rows'])} "
                       f"| {r['verdict']} |")
    out += ["", "**`silent-stop`** (seconds)", "",
            "| Run | Setup | Detected | From last success | From inject | Verdict |",
            "|---|---|---|---|---|---|"]
    for n, setup, r in dr_rows("silent-stop", found):
        if r is None:
            out.append(f"| {n} | {setup} | {NOT_YET} | {NOT_YET} | {NOT_YET} | {NOT_YET} |")
        elif r["detected"]:
            out.append(f"| {n} | {setup} | yes | {num(r['detection_seconds_from_last_success'])} "
                       f"| {num(r['detection_seconds_from_inject'])} | {r['verdict']} |")
        else:
            window = f"none within {num(r['observation_window_seconds'])} s"
            out.append(f"| {n} | {setup} | no | {window} | {window} | {r['verdict']} |")
    return "\n".join(out)


def stat(values: list[float]) -> str:
    if not values:
        return "–"
    med = statistics.median(values)
    return f"{med:.0f} ({min(values):.0f}–{max(values):.0f})"


def table(runs: list[dict]) -> str:
    head = ("| Drill | Alert | Runs | Inject → firing | Firing → mitigated | Mitigated → resolved "
            "| Within max | Healthy after |\n|---|---|---|---|---|---|---|---|")
    if not runs:
        return head + "\n| – | – | 0 | – | – | – | – | – |"
    rows = []
    for drill in sorted({r["drill"] for r in runs}):
        mine = [r for r in runs if r["drill"] == drill]
        alerts = sorted({a for r in mine for a in r["alerts"]})
        for alert in alerts:
            have = [r for r in mine if alert in r["alerts"]]
            cells = [stat([v for r in have if (v := r["alerts"][alert]["seconds"][i]) is not None])
                     for i in INTERVALS]
            within = sum(1 for r in have if all(r["within_max"].values()))
            healthy = sum(1 for r in have if r["health_after_cleanup"])
            rows.append(f"| {drill} | `{alert}` | {len(have)} | " + " | ".join(cells)
                        + f" | {within}/{len(have)} | {healthy}/{len(have)} |")
    return head + "\n" + "\n".join(rows)


def render(readme: str, runs: list[dict], dr: dict[tuple[str, int], dict] | None = None) -> str:
    if BEGIN not in readme or END not in readme:
        raise ResultError(f"README.md has no {BEGIN} ... {END} markers")
    before, rest = readme.split(BEGIN, 1)
    _, after = rest.split(END, 1)
    note = "Seconds: median (min–max). Generated from `results/*.json`; do not edit by hand."
    out = f"{before}{BEGIN}\n{note}\n\n{table(runs)}\n{END}{after}"
    if DR_BEGIN in out or DR_END in out:
        if DR_BEGIN not in out or DR_END not in out or out.index(DR_BEGIN) > out.index(DR_END):
            raise ResultError(f"README.md has an incomplete {DR_BEGIN} ... {DR_END} block")
        before, rest = out.split(DR_BEGIN, 1)
        _, after = rest.split(DR_END, 1)
        note = "Generated from `results/*.json`; do not edit by hand."
        out = f"{before}{DR_BEGIN}\n{note}\n\n{dr_table(dr or {})}\n{DR_END}{after}"
    return out


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args(argv)
    readme = root / "README.md"
    try:
        current = readme.read_text(encoding="utf-8")
        new = render(current, load(root / "results"), load_dr(root / "results"))
    except ResultError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    if args.check:
        if new != current:
            print("README.md results table is out of date: run tools/results_table.py", file=sys.stderr)
            return 1
        print("README.md results table is up to date")
        return 0
    readme.write_text(new, encoding="utf-8", newline="\n")
    print("README.md results table rewritten")
    return 0


if __name__ == "__main__":
    sys.exit(main())
