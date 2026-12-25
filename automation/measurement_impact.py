"""Compare the rebuilt summary workbooks with a named V2 commit.

Run `python -m automation.measurement_impact BASE OUTPUT.csv` in a checkout.
The CSV covers every saved dietary view. Manuscript counts use the three
primary sites, subexposures enabled, latest publication per cohort.
"""
from collections import Counter
from io import BytesIO
from pathlib import Path
import argparse
import csv
import json
import subprocess

from openpyxl import load_workbook


PRIMARY = ("prostate_cancer", "bladder_cancer", "kidney_and_renal_pelvis_cancer")
DEFAULT = Path("summary/yes/cohort_latest")
PREFIX = "exposures_meta_analysis_"
FIELDS = ("k", "rr", "ci_lower", "ci_upper", "pi_lower", "pi_upper",
          "i2_percent", "egger_p", "total_n", "total_cases")


def _read(data, name):
    book = load_workbook(BytesIO(data), read_only=True, data_only=True)
    try:
        cells = iter(book["Sheet1"].values)
        header = next(cells)
        if (header[0] != "Exposure" or header[1] not in ("number estimates", "number studies")
                or header[2:] != ("Pooled RR", "lower CI RR", "upper CI RR", "lower PI RR",
                                  "upper PI RR", "I^2 (%)", "eggers p-value", "total N", "total Cases")):
            raise ValueError(f"Unexpected column order in {name}: {header}")
        rows = {}
        for exposure, *values in cells:
            if not exposure or exposure in rows or not values[0]:
                raise ValueError(f"Missing count or duplicate exposure in {name}: {exposure}")
            rows[exposure] = dict(zip(FIELDS, values, strict=True))
        metadata = {tab: list(book[tab].values) for tab in ("Analysis mode", "Endpoint and baseline")
                    if tab in book.sheetnames}
        return rows, metadata
    finally:
        book.close()


def _totals(sites):
    counts, pooled = {}, set()
    for site in PRIMARY:
        rows = sites[site]
        eligible = {key: row for key, row in rows.items() if row["k"] >= 2}
        pooled.update(eligible)
        counts[site] = dict(any=len(rows), pooled=len(eligible),
                            higher=sum(r["ci_lower"] > 1 for r in eligible.values()),
                            lower=sum(r["ci_upper"] < 1 for r in eligible.values()))
    totals = {k: sum(row[k] for row in counts.values()) for k in ("any", "pooled", "higher", "lower")}
    totals["distinct_pooled_exposures"] = len(pooled)
    return dict(primary_totals=totals, sites=counts,
                prostate_lycopene=sites["prostate_cancer"].get("lycopene"))


def compare(root, base, output_path):
    """Write only dietary changes and reject any changed combined estimate or denominator."""
    root, output_path = Path(root), Path(output_path)

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root)

    old = {Path(p) for p in git("ls-tree", "-r", "--name-only", base, "--", "summary")
           .decode().splitlines() if p.endswith(".xlsx")}
    new = {p.relative_to(root) for p in (root / "summary").rglob("*.xlsx")}
    if not old or old != new:
        raise ValueError(f"Workbook inventory changed: {sorted(old ^ new)}")
    changes, checked = [], Counter()
    views = {period: {"combined": {}, "dietary": {}} for period in ("previous", "current")}
    for path in sorted(old):
        site, mode = path.stem.removeprefix(PREFIX).rsplit("_", 1)
        before, settings = _read(git("show", f"{base}:{path.as_posix()}"), path)
        after, updated = _read((root / path).read_bytes(), path)
        if settings != updated:
            raise ValueError(f"Changed scope or baseline metadata in {path}")
        checked[mode] += 1
        if path.parent == DEFAULT and site in PRIMARY:
            views["previous"][mode][site] = before
            views["current"][mode][site] = after
        for exposure in sorted(before.keys() | after.keys()):
            left, right = before.get(exposure), after.get(exposure)
            if left == right:
                continue
            if mode != "dietary":
                raise ValueError(f"Combined result changed in {path} for {exposure}: {left} -> {right}")
            change = "added" if left is None else "removed" if right is None else "changed"
            row = dict(view=path.parent.relative_to("summary").as_posix(), disease=site,
                       exposure=exposure, change=change)
            for field in FIELDS:
                row[f"previous_{field}"] = (left or {}).get(field)
                row[f"current_{field}"] = (right or {}).get(field)
            changes.append(row)
    report = {period: {mode: _totals(sites) for mode, sites in versions.items()}
              for period, versions in views.items()}
    report.update(combined_workbooks=checked["combined"], dietary_workbooks=checked["dietary"],
                  changed_dietary_rows=len(changes))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="") as stream:
        columns = ["view", "disease", "exposure", "change"]
        columns += [f"{period}_{field}" for field in FIELDS for period in views]
        writer = csv.DictWriter(stream, fieldnames=columns, lineterminator="\n")
        writer.writeheader()
        writer.writerows(changes)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base")
    parser.add_argument("output_path", type=Path)
    args = parser.parse_args()
    print(json.dumps(compare(Path(__file__).resolve().parents[1], args.base, args.output_path), indent=2))
