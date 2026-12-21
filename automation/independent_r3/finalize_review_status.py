"""Verify the review-only revision and refresh summary input fingerprints."""
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess

from install_review_status import BASE, ROOT, SCREENING, SOURCES, STATUS, VERSION
from automation.autonomous_monthly import validate_completed_release
from automation.sync_sources import bound, load_overlay, read, sha, write
from summary_outputs import _current, input_fingerprint, summary_dir

AUDIT = ROOT / "evidence-revisions" / VERSION
PREVIOUS = ROOT / "evidence-revisions/r3-followup-2026-12-15/release.json"


def verify_scope(scope, baseline):
    """Check that the reviewed version only removed pending flags from exclusions."""
    folder = ROOT / "updates" / scope
    old_path = bound(ROOT / "updates", baseline["manifest"])
    if sha(old_path) != baseline["sha256"]:
        raise ValueError("Previous scope manifest mismatch")
    old = read(old_path)["files"]
    current = load_overlay(ROOT, scope)
    new = current["files"]
    primary, secondary = SCREENING[scope]
    binding = secondary if scope == "MetaVir" else "combined/provisional_ui/manifest.json"
    if (current["run_id"] != VERSION or current["r3_review"]["baseline"] != baseline
            or old.keys() != new.keys() or {k for k in old if old[k] != new[k]} != {primary, binding}):
        raise ValueError("Unexpected changes to analysis inputs")

    def packet(files, key):
        return read(bound(folder, files[key]["stored_path"]))

    before, after = packet(old, primary), packet(new, primary)
    changed = 0
    for a, b in zip(before["results"], after["results"], strict=True):
        if a == b:
            continue
        if (a["eligibility"] != "EXCLUDE" or a["r3_human_review_pending"] is not True
                or b["r3_human_review_pending"] is not False):
            raise ValueError("Unexpected change to a study")
        a["r3_human_review_pending"] = False
        changed += 1
    if before != after or changed != current["r3_review"]["flags_changed"]:
        raise ValueError("Screening content changed beyond pending flags")
    del before, after
    before, after = packet(old, binding), packet(new, binding)
    if scope == "MetaVir":
        before["authoritative_results_digest"] = after["authoritative_results_digest"]
    else:
        before["protected_source_hashes"][primary] = new[primary]["sha256"]
    if before != after:
        raise ValueError("Unexpected change to dependent evidence")
    return changed


def refresh_fingerprints(parent):
    # The overlay index is hashed by summary_outputs even when every analysis
    # cell is identical. Keep the existing workbooks, figures and generation dates.
    inventory = dict(parent["summary_sha256"])
    for mode in ("yes", "no"):
        fingerprints = {s: input_fingerprint(ROOT, s, mode) for s in SOURCES}
        for latest in (False, True):
            folder = summary_dir(ROOT, SOURCES[0], mode, latest, False)
            path = folder / "summary_manifest.json"
            name = str(path.relative_to(ROOT))
            original = subprocess.check_output(["git", "show", f"{BASE}:{name}"], cwd=ROOT)
            text = original.decode()
            sources = json.loads(original)["sources"]
            for s, fingerprint in fingerprints.items():
                token = f'"input_sha256": "{sources[s]["input_sha256"]}"'
                if text.count(token) != 1:
                    raise ValueError(f"Unexpected fingerprint for {s} in {name}")
                text = text.replace(token, f'"input_sha256": "{fingerprint}"')
            if path.read_bytes() not in (original, text.encode()):
                raise ValueError(f"Unexpected summary edits in {name}")
            path.write_bytes(text.encode())
            if not all(_current(folder, fp, s) for s, fp in fingerprints.items()):
                raise ValueError(f"Summary verification failed for {name}")
            inventory[name] = sha(path)
    return inventory


def finalize():
    parent = read(PREVIOUS)
    baseline = read(AUDIT / "previous_overlay_index.json")
    if parent["active_overlay_index"] != baseline:
        raise ValueError("Unexpected revision parent")
    changes = {s: verify_scope(s, baseline["sources"][s]) for s in SOURCES}
    summary = refresh_fingerprints(parent)
    code = set(parent["code_sha256"]) | {"automation/autonomous_scope.py", "automation/autonomous_monthly.py"}
    code.update(str(p.relative_to(ROOT)) for p in Path(__file__).resolve().parent.iterdir()
                if p.suffix in {".py", ".mjs"})
    receipt = {k: parent[k] for k in ("schema_version", "repository", "parent_monthly", "parent_audit_artifact_sha256")}
    receipt.update(revision_id=VERSION, status="completed", completed_at=datetime.now(timezone.utc).isoformat(),
                   active_overlay_index=read(ROOT / "updates/manifest.json"), baseline_release=BASE,
                   review_manifest_sha256=sha(ROOT / STATUS.parent / "manifest.json"),
                   excluded_comparisons_closed=changes, new_search_performed=False, new_screening_performed=False,
                   summary_sha256=summary, code_sha256={name: sha(ROOT / name) for name in code})
    write(AUDIT / "release.json", receipt)
    print(validate_completed_release(ROOT))


if __name__ == "__main__":
    finalize()
