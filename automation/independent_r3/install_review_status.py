"""Publish the December review flags without re-screening or recalculating studies."""
import csv
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from automation.independent_r3.targeted_pooling import SCREENING
from automation.sync_sources import SOURCES, bound, load_overlay, read, sha, write

VERSION = "r3-review-2026-12-21"
BASE = "ae09802bba3646bb00e9c5e139167f82d4ee14ef"
BASE_INDEX = "2d767d5fc0c3507b936a97b28ab2c51f2a4419287456afca1ebbdd18e8ec96d5"
STATUS = Path("updates/independent_r3/2026-12-21/review_status.csv")
FLAG = "r3_human_review_pending"


def _decisions(path):
    by_scope = {scope: {} for scope in SOURCES}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            statuses = by_scope[row["scope"]]
            cid = row["context_id"]
            if cid in statuses or cid.partition("|")[0] != row["pmid"]:
                raise ValueError(f"Duplicate or mismatched review context {cid}")
            statuses[cid] = {"true": True, "false": False}[row["human_review_pending"]]
    return by_scope


def _project(scope, manifest, statuses):
    """Only exclusions lose their last question, so no analysis cache can change."""
    folder = ROOT / "updates" / scope
    primary, provisional = SCREENING[scope]
    companion = provisional if scope == "MetaVir" else "combined/provisional_ui/manifest.json"
    files = manifest["files"]

    def verified(relative):
        entry = files[relative]
        path = bound(folder, entry["stored_path"])
        if sha(path) != entry["sha256"]:
            raise ValueError(f"Unverified source {relative}")
        return read(path)

    def save(relative, packet):
        path = folder / "versions" / VERSION / "files" / relative
        write(path, packet)
        files[relative] = {"sha256": sha(path), "stored_path": str(path.relative_to(folder)),
                           "original_sha256": files[relative]["original_sha256"],
                           "run_id": VERSION, "source_commit": BASE}

    screening = verified(primary)
    seen = set()
    edits = 0
    for row in screening["results"]:
        if row.get(FLAG) is None:
            continue
        cid = row["context_id"]
        if (cid in seen or cid not in statuses or cid.partition("|")[0] != str(row["pmid"])
                or type(row[FLAG]) is not bool):
            raise ValueError(f"Unmatched R3 record in {primary}: {cid}")
        seen.add(cid)
        if row[FLAG] != statuses[cid]:
            if row["eligibility"] != "EXCLUDE" or statuses[cid]:
                raise ValueError(f"Review change outside excluded comparisons: {cid}")
            row[FLAG] = False
            edits += 1
    if not seen or seen != statuses.keys():
        raise ValueError(f"Incomplete {scope} review coverage")
    save(primary, screening)
    bindings = verified(companion)
    if scope == "MetaVir":
        records = {r["context_id"]: r for r in screening["results"]}
        bindings["authoritative_results_digest"] = hashlib.sha256(
            json.dumps(records, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    else:
        bindings["protected_source_hashes"][primary] = files[primary]["sha256"]
    save(companion, bindings)
    return {"contexts": len(seen), "pending_contexts": sum(statuses.values()),
            "flags_changed": edits, "files_changed": 2}


def install():
    index_path = ROOT / "updates/manifest.json"
    if sha(index_path) != BASE_INDEX:
        raise ValueError("Requires the December 15 V2 overlay index")
    index = read(index_path)
    checksum = sha(ROOT / STATUS)
    review_manifest = ROOT / STATUS.parent / "manifest.json"
    if read(review_manifest)["files"][STATUS.name] != checksum:
        raise ValueError("Review status does not match its manifest")
    decisions = _decisions(ROOT / STATUS)
    write(ROOT / "evidence-revisions" / VERSION / "previous_overlay_index.json", index)
    counts = {}
    for scope in SOURCES:
        manifest = load_overlay(ROOT, scope)
        counts[scope] = _project(scope, manifest, decisions[scope])
        manifest.update(kind="evidence_scope_revision", run_id=VERSION, new_search_performed=False,
                        new_screening_performed=False,
                        r3_review={"baseline": index["sources"][scope], "path": str(STATUS),
                                   "review_status_sha256": checksum,
                                   "manifest_sha256": sha(review_manifest), **counts[scope]})
        path = ROOT / "updates" / scope / "versions" / VERSION / "manifest.json"
        write(path, manifest)
        index["sources"][scope] = {"manifest": str(path.relative_to(ROOT / "updates")), "sha256": sha(path)}
    if sha(index_path) != BASE_INDEX or sha(ROOT / STATUS) != checksum:
        raise ValueError("Inputs changed during review projection")
    write(index_path, index)
    return counts


if __name__ == "__main__":
    print(json.dumps(install(), indent=2))
