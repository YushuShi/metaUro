"""Rebuild reviewed study contrasts from V2, retaining the screening history.

Run prepare, then yes and no, rebuild sample-size defaults, and run finalize.
"""
import argparse
import csv
from datetime import datetime, timezone
from copy import deepcopy
from pathlib import Path
import subprocess
import sys

from automation.autonomous_monthly import runtime_manifest, summary_inventory, validate_completed_release
from automation.estimate_preference import choose, contrast, selected, sex
from automation.sex_standardization import assign_views, baselines, identify
from automation.independent_r3.targeted_pooling import seal
from automation.publish_intake_view import verify_views
from automation.sync_sources import allowed, assembled_source, load_overlay, read, sha, write
from summary_outputs import SOURCES, cache_dir, ensure_current

ROOT = Path(__file__).resolve().parents[1]
VERSION = "estimate-preference-2026-12-26"
BASE = "2ce03554bd85142f950558f3d8b1fa2828f94c7b"
AUDIT = ROOT / "evidence-revisions" / VERSION
PARENT = ROOT / "evidence-revisions/intake-2026-12-25/release.json"
INDEX = ROOT / "updates/manifest.json"
DECISIONS = AUDIT / "reviewed_effects.json"
RULE = ROOT / "automation/estimate_preference.py"


def revise(rows, reviews, eligible, matched, disease, catalog, settings, source):
    before = {id(r): selected(r) for r in rows}
    modified = set()
    for row in list(rows):
        eid = row.get("Effect ID")
        item = reviews["replacements"].get(eid)
        if not item:
            continue
        if str(row["PMID"]) != str(item["pmid"]) or row.get("context_id") not in (None, item["context_id"]):
            raise ValueError(("Misbound review", eid, row.get("context_id")))
        patch = item["patch"]
        row.update(patch, estimate_selection_revision=VERSION)
        if item.get("contrast_class"):
            row["reviewed_contrast"] = item["contrast_class"]
        if eid in reviews["verified_wald_only"]:
            # Table reports a valid ratio and interval, with no model-specific N.
            if row.get("Sample Size") is not None:
                raise ValueError("Unexpected N")
            row["r3_wald_poolable"] = True
        matched.add(eid)
        modified.add(id(row))
        for alt in reviews["sex_alternatives"].get(eid, []):
            if str(alt["pmid"]) != str(row["PMID"]) or alt["context_id"] != item["context_id"]:
                raise ValueError(("Incorrect stratum", eid))
            other = deepcopy(row)
            other.update(alt["patch"], subexposure_pooling_selected=False,
                         reviewed_contrast=alt["contrast_class"], sex_review_priority=True)
            identify(other, row, sex(other))
            rows.append(other)

    # The inherited RCC estimate must remain available in its own scope.
    # Replace it only where the same study reports a direct all-renal result.
    by_id = {r.get("Effect ID"): r for r in rows}
    for direct, child in reviews["direct_over_inherited"].items():
        if direct in by_id and child in by_id and selected(by_id[child]) and eligible(by_id[direct]):
            for eid, keep in [(direct, True), (child, False)]:
                row = by_id[eid]
                reason = ("Direct estimate for the requested cancer outcome." if keep else
                          "Same study reports a direct estimate for the requested cancer outcome.")
                row.update(subexposure_pooling_selected=keep, subexposure_pooling_reason=reason)
                if "disease_hierarchy_pooling_selected" in row:
                    row.update(disease_hierarchy_pooling_selected=keep, disease_hierarchy_pooling_reason=reason)

    choose(rows, eligible, reviews["preferred"])
    if source == "metaPee":
        risks = baselines(catalog, settings.normalize_settings(None, catalog), disease, settings.resolve_baseline)
        assign_views(rows, eligible, risks, settings.ratio_to_rr)
    for row in rows:
        if id(row) not in before or before[id(row)] != selected(row) or "estimate_sex_views" in row:
            modified.add(id(row))
            row["estimate_selection_revision"] = VERSION
    return modified


def stage_source(source):
    data = assembled_source(ROOT, source)
    sys.path[:0] = [str(ROOT / "runtime_code" / source), str(data), str(ROOT / "automation/independent_r3")]
    from scripts.subexposure_policy import eligible_for_selection
    import refresh_adjudicated_caches as refresh
    import analysis_settings_backend as settings
    catalog = read(data / "static/seer-baseline.json")

    reviews = read(DECISIONS)
    stage = ROOT / "updates" / source / "versions" / VERSION / "files"
    if stage.exists():
        raise ValueError("Refusing to overwrite an existing release")
    paths = set((data / "combined").rglob("*_incidence_true_*.json"))
    if source == "MetaVir":
        paths.update((data / "Subexposure_results").rglob("*_incidence_true_*.json"))
    parents, matched, changes = [], set(), set()
    for path in sorted(paths):
        rel = path.relative_to(data)
        if not allowed(str(rel)):
            continue
        packet = read(path)
        if packet.get("canonical_track") != "combined":
            continue
        if packet.get("disease_hierarchy_materialization"):
            parents.append(rel)
        rows = packet.get("studies") or []
        old = [(r.get("Effect Size"), r.get("Gender"), selected(r)) for r in rows]
        modified = revise(rows, reviews, eligible_for_selection, matched,
                          packet.get("disease") or packet.get("cancer"), catalog, settings, source)
        if not modified:
            continue
        # Remove obsolete display conversions. The runtime rebuilds these from
        # the selected raw estimates, including user-specific baseline settings.
        packet["all_studies"] = deepcopy(rows)
        write(stage / rel, packet)
        old.extend([(None, None, None)] * (len(rows) - len(old)))
        for row, prior in zip(rows, old):
            if id(row) in modified:
                changes.add((row.get("context_id"), row.get("Effect ID"), *prior,
                             row.get("Effect Size"), row.get("Gender"), selected(row)))
    for rel in parents:
        if not (stage / rel).exists():
            packet = read(data / rel)
            hashes = packet["disease_hierarchy_materialization"]["source_hashes"]
            if any((stage / rel.parent.parent / name).exists() for name in hashes):
                write(stage / rel, packet)
    write(AUDIT / f"matched_{source}.json", sorted(matched))
    with (AUDIT / f"changes_{source}.csv").open("w", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(["context", "effect_id", "prior_effect", "prior_sex", "prior_selected",
                         "new_effect", "new_sex", "new_selected"])
        writer.writerows(sorted(changes, key=str))
    refresh.BATCH, refresh.VERSION = AUDIT, VERSION
    refresh.refresh(source)
    seal(source, data, stage, VERSION)


def publish_source(source, previous):
    folder = ROOT / "updates" / source
    version = folder / "versions" / VERSION
    stage = version / "files"
    manifest = load_overlay(ROOT, source)
    for path in sorted(stage.rglob("*.json")):
        relative = str(path.relative_to(stage))
        if not allowed(relative):
            raise ValueError(f"Unexpected overlay file {relative}")
        baseline = ROOT / "sources" / source / relative
        manifest["files"][relative] = dict(sha256=sha(path), stored_path=str(path.relative_to(folder)),
            original_sha256=sha(baseline) if baseline.is_file() else None, source_commit=BASE, run_id=VERSION)
    manifest.update(run_id=VERSION, kind="evidence_scope_revision",
                    new_search_performed=False, new_screening_performed=False,
                    estimate_preference={"baseline": previous, "reviewed_sha256": sha(DECISIONS),
                                         "selector_sha256": sha(RULE)})
    path = version / "manifest.json"
    write(path, manifest)
    return {"manifest": str(path.relative_to(ROOT / "updates")), "sha256": sha(path)}


def prepare():
    index = read(INDEX)
    if index != read(PARENT)["active_overlay_index"]:
        raise ValueError("Expected the intake view release")
    write(AUDIT / "previous_overlay_index.json", index)
    matched = set()
    processes = {}
    for source in SOURCES:
        print("Preparing", source, flush=True)
        processes[source] = subprocess.Popen(
            [sys.executable, "-B", "-m", "automation.publish_estimate_preference", source], cwd=ROOT)
    if any([process.wait() for process in processes.values()]):
        raise RuntimeError("Failed to prepare one or more evidence sources")
    for source in SOURCES:
        matched.update(read(AUDIT / f"matched_{source}.json"))
        index["sources"][source] = publish_source(source, index["sources"][source])
    missing = read(DECISIONS)["replacements"].keys() - matched
    if missing:
        raise ValueError(f"Unmatched decisions: {missing}")
    write(INDEX, index)
    for source in SOURCES:
        print(assembled_source(ROOT, source), flush=True)


def rebuild(mode):
    for latest in (True, False):
        for source in SOURCES:
            if load_overlay(ROOT, source)["run_id"] != VERSION:
                raise ValueError("Run prepare before rebuilding summaries")
            print("Building", source, mode, "latest" if latest else "all", flush=True)
            ensure_current(ROOT, source, mode, keep_latest_cohort=latest)


def impact(base=BASE, audit=AUDIT):
    from automation.measurement_impact import _read, _totals, FIELDS, PRIMARY, DEFAULT, PREFIX
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT)
    paths = {Path(name) for name in git("ls-tree", "-r", "--name-only", base, "--", "summary")
             .decode().splitlines() if name.endswith(".xlsx")}
    if not paths or paths != {p.relative_to(ROOT) for p in (ROOT / "summary").rglob("*.xlsx")}:
        raise ValueError("Unexpected workbook inventory")
    views = {period: {"combined": {}, "dietary": {}} for period in ("previous", "current")}
    changes = []
    for path in sorted(paths):
        disease, group = path.stem.removeprefix(PREFIX).rsplit("_", 1)
        before, old_settings = _read(git("show", f"{base}:{path}"), path)
        after, new_settings = _read((ROOT / path).read_bytes(), path)
        if old_settings != new_settings:
            raise ValueError(f"Unexpected scope change: {path}")
        if path.parent == DEFAULT and disease in PRIMARY:
            views["previous"][group][disease] = before
            views["current"][group][disease] = after
        for exposure in sorted(before.keys() | after.keys()):
            a, b = before.get(exposure, {}), after.get(exposure, {})
            if a == b:
                continue
            line = [str(path.parent.relative_to("summary")), disease, group, exposure]
            line.extend(value.get(k) for k in FIELDS for value in (a, b))
            changes.append(line)
    with (audit / "result_changes.csv").open("w", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(["view", "disease", "measurement", "exposure"] +
                        [f"{period}_{k}" for k in FIELDS for period in views])
        writer.writerows(changes)
    report = {period: {group: _totals(v) for group, v in modes.items()} for period, modes in views.items()}
    report.update(workbooks=len(paths), changed_rows=len(changes))
    write(audit / "impact.json", report)


def audit_views():
    seen = {}
    derived, groups = set(), set()
    for source in SOURCES:
        overlay = load_overlay(ROOT, source)
        if (overlay["run_id"] != VERSION or overlay["estimate_preference"]["selector_sha256"] != sha(RULE)
                or overlay["estimate_preference"]["reviewed_sha256"] != sha(DECISIONS)):
            raise ValueError("The active overlay does not match its reviewed inputs")
        for mode in ("yes", "no"):
            base = cache_dir(ROOT, source, mode)
            for path in sorted(base.glob("*/*_incidence_true_all.json")):
                for r in read(path)["studies"]:
                    key = (source, r["Effect ID"])
                    seen[key] = (str(r["PMID"]), r.get("context_id"), sex(r), contrast(r),
                                 r.get("comparison_type"), r.get("estimate_selection_revision") == VERSION)
                    groups.add((source, r.get("Direct Exposure") or path.parent.name))
                    if r.get("sex_pair"):
                        derived.add(key)
                        if (set(r["sex_pair"]) != {"male", "female"} or r["Effect Type"] != "RR"
                            or r.get("estimate_sex_views") != ["both"] or not selected(r)):
                            raise ValueError(f"Inconsistent combined result in {path}")
                        if abs(sum(r["sex_standardization"]["rr_weights"].values()) - 1) > 1e-10:
                            raise ValueError(f"Invalid risk weights in {path}")
    with (AUDIT / "estimate_audit.csv").open("w", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(["source", "effect_id", "pmid", "context", "sex", "contrast_category",
                         "reported_comparison", "revised_or_added"])
        for key in sorted(seen):
            writer.writerow([*key, *seen[key]])
    return dict(effect_ids=len(seen), exposure_source_groups=len(groups), standardized_contrasts=len(derived))


def finalize():
    runtime_manifest(ROOT)
    verify_views()
    parent = read(PARENT)
    if read(AUDIT / "previous_overlay_index.json") != parent["active_overlay_index"]:
        raise ValueError("Unexpected prior release")
    checks = audit_views()
    impact()
    files = set(parent["code_sha256"]) | {
        "app.py", "automation/autonomous_monthly.py", "automation/autonomous_projection.py",
        "automation/estimate_preference.py", "automation/sex_standardization.py",
        "automation/independent_r3/r3_protocol.py", "automation/publish_estimate_preference.py",
        "automation/independent_r3/refresh_adjudicated_caches.py", "automation/independent_r3/targeted_pooling.py",
        "cohort_identity.py", "runtime_code/metaPee/analysis_settings_backend.py",
        "runtime_code/manifest.json", "runtime_code/monthly/manifest.json",
        "sex_ui.py", "static/analysis-settings.js", "templates/settings.html",
        "tests/test_estimate_preference.py", "tests/test_autonomous_monthly.py",
        "tests/test_sex_standardization.py", "tests/test_monthly_estimate_selection.py",
        "tests/test_sex_ui.py", "tests/settings.test.js",
        *(str(path.relative_to(ROOT)) for path in AUDIT.iterdir() if path.name != "release.json")}
    keys = ("schema_version", "repository", "parent_monthly", "parent_audit_artifact_sha256")
    receipt = {key: parent[key] for key in keys}
    receipt.update(revision_id=VERSION, status="completed", completed_at=datetime.now(timezone.utc).isoformat(),
                   active_overlay_index=read(INDEX), baseline_release=BASE, previous_receipt_sha256=sha(PARENT),
                   new_search_performed=False, new_screening_performed=False, estimate_audit=checks,
                   summary_sha256=summary_inventory(ROOT), code_sha256={name: sha(ROOT / name) for name in files})
    write(AUDIT / "release.json", receipt)
    print(validate_completed_release(ROOT))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=("prepare", "yes", "no", "finalize", *SOURCES))
    step = parser.parse_args().step
    if step == "prepare":
        prepare()
    elif step == "finalize":
        finalize()
    elif step in SOURCES:
        stage_source(step)
    else:
        rebuild(step)
