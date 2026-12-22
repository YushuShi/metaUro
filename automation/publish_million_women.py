"""Publish the December 22, 2026 cohort-name correction on the December 21 release.

Run from that release with the corrected cohort_identity.py and this module.
The saved evidence, source metadata, include-all views and prior receipts stay intact.
"""
from datetime import datetime, timezone
from pathlib import Path
import argparse
import copy
import json

from automation.autonomous_monthly import validate_completed_release
from automation.sync_sources import load_overlay, read, sha, write
from summary_outputs import SOURCES, _current, ensure_current, input_fingerprint, summary_dir

ROOT = Path(__file__).resolve().parents[1]
VERSION = "million-women-2026-12-22"
BASE = "60d083861cb17f5bff0c4b9f37168e4b3f1d634d"
AUDIT = ROOT / "evidence-revisions" / VERSION
PARENT = ROOT / "evidence-revisions/r3-review-2026-12-21/release.json"
INDEX = ROOT / "updates/manifest.json"


def prepare():
    parent = read(PARENT)
    index = read(INDEX)
    if index != parent["active_overlay_index"]:
        raise ValueError("Expected December 21 evidence revision")
    validate_completed_release(ROOT)
    write(AUDIT / "previous_overlay_index.json", index)
    for source in SOURCES:
        manifest = load_overlay(ROOT, source)
        manifest.update(run_id=VERSION, kind="evidence_scope_revision",
                        new_search_performed=False, new_screening_performed=False,
                        cohort_correction={"baseline": index["sources"][source],
                                           "policy_sha256": sha(ROOT / "cohort_identity.py"),
                                           "cohort": "Million Women Study"})
        path = ROOT / "updates" / source / "versions" / VERSION / "manifest.json"
        write(path, manifest)
        index["sources"][source] = {"manifest": str(path.relative_to(ROOT / "updates")), "sha256": sha(path)}
    write(INDEX, index)


def rebuild(mode):
    if load_overlay(ROOT, "metaPee")["run_id"] != VERSION:
        raise ValueError("Run prepare before rebuilding summaries")
    ensure_current(ROOT, "metaPee", mode, keep_latest_cohort=True)


def check_selection(folder, previous, new):
    from io import BytesIO
    from openpyxl import load_workbook
    import subprocess

    expected = {
        ("Renal cell carcinoma", "combined"): 28,
        ("Renal cell carcinoma", "dietary"): 28,
        ("Kidney and renal pelvis cancer", "combined"): 38,
        ("Kidney and renal pelvis cancer", "dietary"): 37,
    }
    changes = {}
    old = previous["cohort_selection_audits_by_source"]
    now = new["cohort_selection_audits_by_source"]
    if old["MetaVir"] != now["MetaVir"]:
        raise ValueError("Unexpected prostate cohort change")
    for before, after in zip(old["metaPee"], now["metaPee"], strict=True):
        if before == after:
            continue
        key = (after["disease"], after["dataset"])
        purported = copy.deepcopy(after)
        added = [r for r in purported["excluded"] if r not in before["excluded"]]
        if (after["exposure"] != "alcohol" or len(added) != 1
                or (added[0]["pmid"], added[0]["retained_pmid"]) != ("21407222", "37587405")):
            raise ValueError(f"Unexpected cohort change for {key}")
        purported["excluded"].remove(added[0])
        purported["excluded_rows"] -= 1
        purported["retained_rows"] += 1
        if purported != before:
            raise ValueError(f"Unexpected additional selection change for {key}")
        changes[key] = after["retained_rows"]
    if changes != expected:
        raise ValueError(f"Unexpected selection totals {changes}")

    def workbook_rows(book):
        return {r[0]: r[1:] for r in list(book["Sheet1"].values)[1:]}

    comparisons = []
    for scope in new["sources"]["metaPee"]["scopes"]:
        disease = new["scopes"][scope]["label"]
        for dataset, entry in new["scopes"][scope]["workbooks"].items():
            file = folder / entry["filename"]
            old_file = subprocess.check_output(["git", "show", f"{BASE}:{file.relative_to(ROOT)}"], cwd=ROOT)
            original = load_workbook(BytesIO(old_file), read_only=True, data_only=True)
            current = load_workbook(file, read_only=True, data_only=True)
            old_rows, rows = workbook_rows(original), workbook_rows(current)
            key = disease, dataset
            exclusions = list(current["Cohort selection"].values)[4:]
            original.close()
            current.close()
            if any(row[0] != disease for row in exclusions):
                raise ValueError(f"Cross-scope exclusions in {file.name}")
            if key in expected:
                old_alcohol, alcohol = old_rows.pop("alcohol"), rows.pop("alcohol")
                if (alcohol[0] != expected[key] or old_alcohol[0] != alcohol[0] + 1
                        or sum(r[1:4] == ("alcohol", "21407222", "37587405") for r in exclusions) != 1):
                    raise ValueError(f"Invalid alcohol comparison in {file.name}")
                comparisons.append(dict(disease=disease, dataset=dataset, estimates=alcohol[0],
                                        rr=alcohol[1], lower=alcohol[2], upper=alcohol[3], i2=alcohol[6]))
            if old_rows != rows:
                raise ValueError(f"Unrelated result changed in {file.name}")
    if len(comparisons) != len(expected):
        raise ValueError("Missing workbook comparison")
    return comparisons


def finalize():
    import subprocess
    from cohort_summary_support import cohort_manifest_current

    baseline = read(AUDIT / "previous_overlay_index.json")
    parent = read(PARENT)
    if parent["active_overlay_index"] != baseline:
        raise ValueError("Unexpected parent")
    for source in SOURCES:
        manifest = load_overlay(ROOT, source)
        previous = read(ROOT / "updates" / baseline["sources"][source]["manifest"])
        if (manifest["run_id"] != VERSION or manifest["files"] != previous["files"]
                or manifest["cohort_correction"]["policy_sha256"] != sha(ROOT / "cohort_identity.py")):
            raise ValueError("Unexpected change to original studies or cohort rules")
    inventory = dict(parent["summary_sha256"])
    comparisons = {}
    for mode in ("yes", "no"):
        fps = {s: input_fingerprint(ROOT, s, mode) for s in SOURCES}
        for latest in (False, True):
            folder = summary_dir(ROOT, "metaPee", mode, latest, False)
            path = folder / "summary_manifest.json"
            name = str(path.relative_to(ROOT))
            previous = json.loads(subprocess.check_output(["git", "show", f"{BASE}:{name}"], cwd=ROOT))
            doc = read(path)
            if latest:
                if not cohort_manifest_current(doc, ROOT) or not _current(folder, fps["metaPee"], "metaPee"):
                    raise ValueError(f"Rebuild latest-cohort results for {mode}")
                comparisons[mode] = check_selection(folder, previous, doc)
                for file in doc["sources"]["metaPee"]["artifacts"]:
                    inventory[str((folder / file).relative_to(ROOT))] = sha(folder / file)
                doc["sources"]["MetaVir"]["metadata"]["cohort_policy_sha256"] = doc["cohort_policy_sha256"]
            # The unchanged all-publication analyses and prostate summaries also
            # hash the overlay index and selection code. Preserve their files.
            for source in SOURCES:
                if not latest or source == "MetaVir":
                    if any(doc["artifacts"][f] != previous["artifacts"][f]
                           for f in previous["sources"][source]["artifacts"]):
                        raise ValueError(f"Unexpected changes to {name} for {source}")
                    doc["sources"][source]["input_sha256"] = fps[source]
            path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
            if not all(_current(folder, fps[s], s) for s in SOURCES):
                raise ValueError(f"Summary validation failed for {name}")
            inventory[name] = sha(path)
    files = set(parent["code_sha256"]) | {
        "automation/publish_million_women.py", "cohort_identity.py", "cohort_summary_support.py",
        "scripts/build_cohort_summaries.py", "data/cohort_registry.json", "data/cohort_record_metadata.json",
    }
    receipt = {k: parent[k] for k in ("schema_version", "repository", "parent_monthly", "parent_audit_artifact_sha256")}
    receipt.update(revision_id=VERSION, status="completed", completed_at=datetime.now(timezone.utc).isoformat(),
                   active_overlay_index=read(INDEX), baseline_release=BASE, previous_receipt_sha256=sha(PARENT),
                   new_search_performed=False, new_screening_performed=False, alcohol_comparisons=comparisons,
                   summary_sha256=inventory, code_sha256={name: sha(ROOT / name) for name in files})
    write(AUDIT / "release.json", receipt)
    print(validate_completed_release(ROOT))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=("prepare", "yes", "no", "finalize"))
    step = parser.parse_args().step
    if step == "prepare":
        prepare()
    elif step == "finalize":
        finalize()
    else:
        rebuild(step)
