"""Publish the food and supplement view of the existing December evidence.

Run "python -m automation.publish_intake_view yes" and the same for "no" on
the measurement release. Generate the sample-size defaults, then run "finalize".
The evidence files, their measurement subtypes and the prior receipt are immutable.
"""
from datetime import datetime, timezone
from pathlib import Path
import argparse

from automation.autonomous_monthly import runtime_manifest, summary_inventory, validate_completed_release
from automation.measurement_impact import compare
from automation.sync_sources import assembled_source, load_overlay, read, sha, write
from summary_outputs import SOURCES, MODES, _current, ensure_current, input_fingerprint, summary_dir

ROOT = Path(__file__).resolve().parents[1]
BASE = "4878c3707d9a15c827d06488e91b3945900f200c"
VERSION = "intake-2026-12-25"
AUDIT = ROOT / "evidence-revisions" / VERSION
PARENT = AUDIT.parent / "measurement-2026-12-25" / "release.json"
INDEX = ROOT / "updates/manifest.json"
LABEL = "Dietary intake or supplement only"


def verify_views():
    fingerprints = {}
    for source in SOURCES:
        for mode in MODES:
            digest = input_fingerprint(ROOT, source, mode)
            for latest in (False, True):
                folder = summary_dir(ROOT, source, mode, latest, False)
                if not _current(folder, digest, source):
                    raise ValueError(f"Stale {source} summary in {folder}")
                meta = read(folder / "summary_manifest.json")["sources"][source]["metadata"]
                if meta.get("dietary_view") != LABEL:
                    raise ValueError(f"Missing intake view in {folder}")
            fingerprints[source, mode] = digest
    return fingerprints


def register_views(parent):
    # These views were generated using the parent evidence and the new filter.
    # Adding the new release ID changes both the runtime path and index hash
    # used in input_fingerprint. Verify the effective files before rebinding.
    before = verify_views()
    index = read(INDEX)
    if index != parent["active_overlay_index"]:
        raise ValueError("Expected the measurement release")
    original = {}
    for source in SOURCES:
        original[source] = assembled_source(ROOT, source)
        previous = load_overlay(ROOT, source)
        manifest = dict(previous, run_id=VERSION, intake_view={
            "label": LABEL, "prior_manifest": index["sources"][source],
            "predicate_sha256": sha(ROOT / "intake_view.py")})
        target = INDEX.parent / source / "versions" / VERSION / "manifest.json"
        write(target, manifest)
        index["sources"][source] = {"manifest": str(target.relative_to(INDEX.parent)),
                                    "sha256": sha(target)}
    write(INDEX, index)
    for source in SOURCES:
        old = original[source]
        new = assembled_source(ROOT, source)
        def inventory(folder):
            return {p.relative_to(folder): p for p in folder.rglob("*")
                    if p.is_file() and p.name != ".complete" and "__pycache__" not in p.parts}
        a, b = inventory(old), inventory(new)
        if a.keys() != b.keys() or any(not path.samefile(b[k]) and sha(path) != sha(b[k])
                                      for k, path in a.items()):
            raise ValueError("Effective evidence changed. Rebuild the summaries.")
    for mode in MODES:
        hashes = {source: input_fingerprint(ROOT, source, mode) for source in SOURCES}
        for latest in (False, True):
            path = summary_dir(ROOT, SOURCES[0], mode, latest, False) / "summary_manifest.json"
            doc = read(path)
            for source in SOURCES:
                entry = doc["sources"][source]
                if entry["input_sha256"] != before[source, mode]:
                    raise ValueError(f"Concurrent summary modification in {path}")
                entry["input_sha256"] = hashes[source]
            write(path, doc)
    verify_views()


def finalize():
    runtime_manifest(ROOT)
    parent = read(PARENT)
    if list((ROOT / "summary").glob(".building-*")):
        raise ValueError("Wait for both builds to finish")
    impact = compare(ROOT, BASE, AUDIT / "intake_changes.csv")
    write(AUDIT / "impact.json", impact)
    if read(INDEX) == parent["active_overlay_index"]:
        register_views(parent)
    for source in SOURCES:
        current = load_overlay(ROOT, source)
        previous = read(INDEX.parent / parent["active_overlay_index"]["sources"][source]["manifest"])
        if (current["run_id"] != VERSION or current["files"] != previous["files"]
                or current["intake_view"]["predicate_sha256"] != sha(ROOT / "intake_view.py")):
            raise ValueError("Unexpected overlay or filter")
    verify_views()
    keys = ("schema_version", "repository", "parent_monthly", "parent_audit_artifact_sha256")
    receipt = {key: parent[key] for key in keys}
    files = set(parent["code_sha256"]) | {
        "intake_view.py", "intake_ui.py", "app.py", "summary_outputs.py", "display_localization.py",
        "automation/publish_intake_view.py", "scripts/build_cohort_summaries.py",
        "sample_size_summary_web.py", "sample_size_prerender.py", "sample_size_defaults.py",
        "templates/sample_size_summary.html", "static/sample-size-summary.js",
        "templates/_about_methodology.html", "templates/_site_header.html", "static/metauro.css",
        *(str(path.relative_to(ROOT)) for path in AUDIT.iterdir() if path.name != "release.json")}
    receipt.update(revision_id=VERSION, status="completed", completed_at=datetime.now(timezone.utc).isoformat(),
                   active_overlay_index=read(INDEX), baseline_release=BASE, previous_receipt_sha256=sha(PARENT),
                   new_search_performed=False, new_screening_performed=False, intake_view=LABEL,
                   summary_sha256=summary_inventory(ROOT), code_sha256={name: sha(ROOT / name) for name in files})
    write(AUDIT / "release.json", receipt)
    print(validate_completed_release(ROOT))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=("yes", "no", "finalize"))
    step = parser.parse_args().step
    if step == "finalize":
        finalize()
    else:
        for source in SOURCES:
            for latest in (False, True):
                ensure_current(ROOT, source, step, keep_latest_cohort=latest)

