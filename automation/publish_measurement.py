"""Rebuild the measurement views from the December 22 V2 release.

Run prepare once, then yes and no, rebuild the sample-size defaults, and
run finalize. Historical screening extractions and review records stay intact.
"""
import argparse
import csv
from datetime import datetime, timezone
from pathlib import Path
import re

from automation.autonomous_monthly import runtime_manifest, summary_inventory, validate_completed_release
from automation.independent_r3.targeted_pooling import seal
from automation.measurement_impact import compare
from automation.sync_sources import allowed, assembled_source, load_overlay, read, sha, write
from measurement_classification import classify_measurement
from summary_outputs import SOURCES, _current, cache_dir, ensure_current, input_fingerprint, summary_dir

ROOT = Path(__file__).resolve().parents[1]
VERSION = "measurement-2026-12-25"
BASE = "75ae1f90c74ad2b5db19184b2c95d04bcbbd3f9b"
AUDIT = ROOT / "evidence-revisions" / VERSION
PARENT = ROOT / "evidence-revisions/million-women-2026-12-22/release.json"
INDEX = ROOT / "updates/manifest.json"
LEGACY = AUDIT / "legacy_measurements.csv"


def slug(value):
    return re.sub(r"[^a-z0-9]+", "_", str(value or "").casefold()).strip("_")


def classify(row, reviewed, defaults):
    """Resolve one estimate. Never propagate a label by article or exposure alone."""
    old = row.get("exposure_measurement_type")
    direct = row.get("Direct Exposure") or row.get("subexposure_source") or row.get("direct_exposure")
    display = row.get("Displayed Exposure") or row.get("hierarchy_requested_exposure")
    default = slug(direct) in defaults or slug(display) in defaults
    if row.get("combined_source") == "adjudicated_journal_r3":
        support = (row.get("exposure_measurement_supporting_text")
                   or (row.get("combined_source_extraction") or {}).get("exposure_measurement"))
        label, rule = classify_measurement(support), "adjudicated_journal_r3"
    elif reviewed:
        label, rule = reviewed["classification"], "reviewed_estimate"
    else:
        label, rule = classify_measurement(old), "structured_label"
    if label == "unclear" and default and not reviewed:
        label, rule = "dietary_intake", "exposure_default"
    # The app also applies exposure defaults when displaying a row. Protect
    # existing explicit measurements that would otherwise be lost at that step.
    if old == label and not (default and label != "dietary_intake"):
        return None
    return {"classification": label, "source": rule, "previous": old}


def publish_source(source, previous, audit):
    data = assembled_source(ROOT, source)
    folder = ROOT / "updates" / source
    version = folder / "versions" / VERSION
    stage = version / "files"
    if stage.exists():
        raise ValueError("Refusing to overwrite an existing measurement release")
    manifest = load_overlay(ROOT, source)
    defaults = {slug(v) for v in read(data / "data/dietary_only_exposures.json")["exposures"]}
    with LEGACY.open() as stream:
        reviewed = {(r["pmid"], r["effect_id"]): r for r in csv.DictReader(stream) if r["source"] == source}
    matched = set()
    paths = set((data / "combined").rglob("*_incidence_true_*.json"))
    if source == "MetaVir":
        paths.update((data / "Subexposure_results").rglob("*_incidence_true_*.json"))
    parents = []
    for path in sorted(paths):
        rel = path.relative_to(data)
        if not allowed(str(rel)):
            continue
        packet = read(path)
        if packet.get("canonical_track") != "combined":
            continue
        if packet.get("disease_hierarchy_materialization"):
            parents.append(rel)
        changed = False
        for name in ("studies", "all_studies"):
            for row in packet.get(name) or []:
                key = (str(row.get("PMID")), row.get("Effect ID"))
                decision = reviewed.get(key)
                if decision:
                    matched.add(key)
                revision = classify(row, decision, defaults)
                if not revision:
                    continue
                label = revision["classification"]
                row["exposure_measurement_type"] = label
                row["measurement_revision"] = revision
                if row.get("exposure_measurement_overridden"):
                    row["exposure_measurement_overridden"] = False
                changed = True
                if name == "studies" and "yes" in rel.parts and "_disease_scope_sources" not in rel.parts:
                    exposure = row.get("Direct Exposure") or row.get("subexposure_source")
                    entry = (source, *key, exposure, revision["previous"], label, revision["source"])
                    audit[entry] = " ".join(str(row.get("exposure_measurement_supporting_text") or "").split())
        if changed:
            write(stage / rel, packet)
    if reviewed.keys() - matched:
        raise ValueError(f"Unmatched estimate decisions: {reviewed.keys() - matched}")
    # Some parent unions suppress a particular child estimate but still
    # reference its source file. Refresh those bindings as well.
    for rel in parents:
        if not (stage / rel).exists():
            packet = read(data / rel)
            hashes = packet["disease_hierarchy_materialization"]["source_hashes"]
            if any((stage / rel.parent.parent / name).exists() for name in hashes):
                write(stage / rel, packet)
    seal(source, data, stage, VERSION)
    for path in sorted(stage.rglob("*.json")):
        relative = str(path.relative_to(stage))
        if not allowed(relative):
            raise ValueError(f"Unexpected overlay file {relative}")
        baseline = ROOT / "sources" / source / relative
        manifest["files"][relative] = dict(sha256=sha(path), stored_path=str(path.relative_to(folder)),
            original_sha256=sha(baseline) if baseline.is_file() else None, source_commit=BASE, run_id=VERSION)
    manifest.update(run_id=VERSION, kind="evidence_scope_revision",
                    new_search_performed=False, new_screening_performed=False,
                    measurement_revision={"baseline": previous, "reviewed_estimates_sha256": sha(LEGACY),
                                          "classifier_sha256": sha(ROOT / "measurement_classification.py")})
    path = version / "manifest.json"
    write(path, manifest)
    return {"manifest": str(path.relative_to(ROOT / "updates")), "sha256": sha(path)}


def prepare():
    index = read(INDEX)
    if index != read(PARENT)["active_overlay_index"]:
        raise ValueError("Expected the December 22 release")
    write(AUDIT / "previous_overlay_index.json", index)
    audit = {}
    for source in SOURCES:
        print("Preparing", source, flush=True)
        index["sources"][source] = publish_source(source, index["sources"][source], audit)
    with (AUDIT / "estimate_changes.csv").open("w") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(["source", "pmid", "effect_id", "exposure", "previous", "classification",
                         "rule", "measurement_evidence"])
        for entry in sorted(audit, key=str):
            writer.writerow([*entry, audit[entry]])
    write(INDEX, index)
    for source in SOURCES:
        print(assembled_source(ROOT, source), flush=True)


def rebuild(mode):
    for source in SOURCES:
        if load_overlay(ROOT, source)["run_id"] != VERSION:
            raise ValueError("Run prepare before rebuilding summaries")
        for latest in (False, True):
            ensure_current(ROOT, source, mode, keep_latest_cohort=latest)


def verify_estimates(source, manifest):
    """Check both modes and both row lists against the exact prior release."""
    previous = read(ROOT / "updates" / manifest["measurement_revision"]["baseline"]["manifest"])
    labels = {}
    count = 0
    for name, entry in manifest["files"].items():
        if entry.get("run_id") != VERSION or "_incidence_true_" not in name:
            continue
        saved = previous["files"].get(name)
        old = (ROOT / "updates" / source / saved["stored_path"] if saved
               else ROOT / "sources" / source / name)
        before, after = read(old), read(ROOT / "updates" / source / entry["stored_path"])
        for field in ("headline", "summary_html", "plot_url", "funnel_plot_url", "baujat_plot_url"):
            if before.get(field) != after.get(field):
                raise ValueError(f"Unexpected combined result change in {name}")
        for field in ("studies", "all_studies"):
            for a, b in zip(before.get(field, []), after.get(field, []), strict=True):
                if a == b:
                    continue
                diff = {key for key in a.keys() | b.keys() if a.get(key) != b.get(key)}
                if diff - {"exposure_measurement_type", "measurement_revision", "exposure_measurement_overridden"}:
                    raise ValueError(f"Unexpected change to {name} in {diff}")
                if b["measurement_revision"]["classification"] != b["exposure_measurement_type"]:
                    raise ValueError(f"Invalid measurement revision in {name}")
    for mode in ("yes", "no"):
        for path in cache_dir(ROOT, source, mode).glob("*/*_incidence_true_all.json"):
            count += 1
            for row in read(path)["studies"]:
                key = row["Effect ID"]
                label = row["exposure_measurement_type"]
                if labels.setdefault(key, label) != label:
                    raise ValueError(f"Inconsistent exposure classification for {source} {key}")
    return {"view_files": count, "distinct_effect_ids": len(labels)}


def finalize():
    runtime_manifest(ROOT)
    parent = read(PARENT)
    verified = {}
    if read(AUDIT / "previous_overlay_index.json") != parent["active_overlay_index"]:
        raise ValueError("Unexpected parent")
    for source in SOURCES:
        manifest = load_overlay(ROOT, source)
        checks = manifest["measurement_revision"]
        if (manifest["run_id"] != VERSION or checks["baseline"] != parent["active_overlay_index"]["sources"][source]
                or checks["classifier_sha256"] != sha(ROOT / "measurement_classification.py")
                or checks["reviewed_estimates_sha256"] != sha(LEGACY)):
            raise ValueError("Measurement inputs changed")
        verified[source] = verify_estimates(source, manifest)
        for mode in ("yes", "no"):
            digest = input_fingerprint(ROOT, source, mode)
            for latest in (False, True):
                if not _current(summary_dir(ROOT, source, mode, latest, False), digest, source):
                    raise ValueError(f"Stale summary for {source} {mode} {latest}")
    results = compare(ROOT, BASE, AUDIT / "dietary_changes.csv")
    write(AUDIT / "impact.json", results)
    files = set(parent["code_sha256"]) | {
        "automation/measurement_impact.py", "automation/publish_measurement.py",
        "measurement_classification.py", "runtime_code/monthly/manifest.json",
        *(str(path.relative_to(ROOT)) for path in AUDIT.iterdir() if path.name != "release.json"),
    }
    receipt = {k: parent[k] for k in ("schema_version", "repository", "parent_monthly", "parent_audit_artifact_sha256")}
    receipt.update(revision_id=VERSION, status="completed", completed_at=datetime.now(timezone.utc).isoformat(),
                   active_overlay_index=read(INDEX), baseline_release=BASE, previous_receipt_sha256=sha(PARENT),
                   new_search_performed=False, new_screening_performed=False, measurement_audit=verified,
                   summary_sha256=summary_inventory(ROOT), code_sha256={name: sha(ROOT / name) for name in files})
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
