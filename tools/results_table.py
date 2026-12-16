#!/usr/bin/env python3
"""Rewrite the drill results table in README.md from results/*.json.

Usage:
    python tools/results_table.py           # rewrite the table between the markers
    python tools/results_table.py --check   # exit 1 if README.md is not up to date,
                                            # or a result file does not match the schema

One row per drill and alert, for each interval (seconds): median, min–max, number of
runs; and how many runs stayed within the maxima of the drill's expected.json.

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BEGIN = "<!-- results:begin (tools/results_table.py) -->"
END = "<!-- results:end -->"
INTERVALS = ("inject_to_firing", "firing_to_mitigated", "mitigated_to_resolved")
REQUIRED = {"schema", "run", "drill", "t_inject", "t_mitigated", "alerts", "expected",
            "within_max", "health_after_cleanup", "evidence"}


class ResultError(Exception):
    pass


def load(results: Path) -> list[dict]:
    runs = []
    for f in sorted(results.glob("*.json")):
        data = json.loads(f.read_text(encoding="utf-8"))
        missing = REQUIRED - data.keys()
        if missing or data.get("schema") != 1 or data.get("run") != f.stem:
            raise ResultError(f"{f.name}: not a schema 1 result (missing {sorted(missing)})")
        for alert, a in data["alerts"].items():
            if set(a.get("seconds", {})) != set(INTERVALS):
                raise ResultError(f"{f.name}: {alert} has no seconds for {', '.join(INTERVALS)}")
        runs.append(data)
    return runs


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


def render(readme: str, runs: list[dict]) -> str:
    if BEGIN not in readme or END not in readme:
        raise ResultError(f"README.md has no {BEGIN} ... {END} markers")
    before, rest = readme.split(BEGIN, 1)
    _, after = rest.split(END, 1)
    note = "Seconds: median (min–max). Generated from `results/*.json`; do not edit by hand."
    return f"{before}{BEGIN}\n{note}\n\n{table(runs)}\n{END}{after}"


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args(argv)
    readme = root / "README.md"
    try:
        current = readme.read_text(encoding="utf-8")
        new = render(current, load(root / "results"))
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
