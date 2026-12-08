"""Verify the adjudication release, accepted cache rows and publication inventory."""
from collections import Counter
import csv
import json
from pathlib import Path

from publish_adjudication import BATCH, BASE_RELEASE, ROOT, SCOPES, VERSION
from automation.sync_sources import load_overlay, read, sha, write
from runtime_code.r3_pooling import sample_size_eligible


def verify():
    source = ROOT/"updates/independent_r3/2026-12-06/paired_extractions.jsonl"
    records = {r["context_id"]: r for line in (BATCH/"adjudicated_extractions.jsonl").read_text().splitlines()
               if (r := json.loads(line))}
    original = {r["context_id"]: r for line in source.read_text().splitlines() if (r := json.loads(line))}
    if original.keys() != records.keys():
        raise ValueError("Paired and adjudicated cohorts differ")
    stats = Counter()
    for record in records.values():
        stats[record["decision"].lower() + "_contexts"] += 1
        if record.get("poolable"):
            stats["poolable_contexts"] += 1
            if record["estimates"][0].get("total_n") is None:
                stats["poolable_without_reported_n"] += 1
    inputs = {}
    for name in ("adjudicated_fields.csv", "fields_for_human_review.csv"):
        with (BATCH/name).open(encoding="utf-8-sig", newline="") as stream:
            inputs[name] = sum(1 for _ in csv.DictReader(stream))
    assert inputs == {"adjudicated_fields.csv": 6723, "fields_for_human_review.csv": 9402}
    files = ["adjudicated_extractions.jsonl", *inputs]
    scopes = {}
    for scope, path in SCOPES.items():
        overlay = load_overlay(ROOT, scope)
        assert overlay["run_id"] == VERSION
        directory = ROOT/"updates"/scope
        entry = overlay["files"][path]
        effective = directory/entry["stored_path"]
        assert sha(effective) == entry["sha256"]
        summarized = {r["context_id"]:r for r in read(effective)["results"]}
        relevant = {cid: r for cid, r in records.items() if r["scope"] == scope}
        for cid, record in relevant.items():
            active = summarized[cid]
            assert active.get("eligibility") == record["decision"] and active.get("evidence_revision") == VERSION
            if record.get("poolable"):
                assert active["final_status"] == "INCLUDE_META"
        selected_without_n = set()
        actually_pooled_without_n = set()
        for relative, item in overlay["files"].items():
            if item.get("run_id") != VERSION:
                continue
            path_on_disk = directory/item["stored_path"]
            assert sha(path_on_disk) == item["sha256"]
            if "_incidence_true_" not in relative:
                continue
            packet = read(path_on_disk)
            actually_pooled_without_n.update(r["context_id"] for r in packet.get("all_studies", [])
                 if r.get("Settings Pooling Selected") is True and r.get("r3_wald_poolable") is True
                 and r.get("Sample Size") is None)
            for row in packet["studies"]:
                if row.get("evidence_revision") != VERSION:
                    continue
                r = relevant[row["context_id"]]
                assert r["decision"] == "INCLUDE"
                assert row["Sample Size"] == r["estimates"][0].get("total_n")
                if row.get("r3_wald_poolable") and row.get("Sample Size") is None:
                    assert sample_size_eligible(row)
                    if row.get("subexposure_pooling_selected") is True:
                        selected_without_n.add(row["context_id"])
        projection = f"projection_{scope}.json"
        recalculation = f"recalculation_{scope}.json"
        files += [projection, recalculation]
        proj, pools = read(BATCH/projection), read(BATCH/recalculation)
        pools["verified_pooled_contexts_with_unknown_n"] = sorted(actually_pooled_without_n)
        write(BATCH/recalculation, pools)
        assert proj["contexts"] == len(relevant)
        assert not proj["contexts_without_cache_cell"]
        scopes[scope] = {"contexts": len(relevant), "source_manifest": f"{scope}/versions/{VERSION}/manifest.json",
                         "source_manifest_sha256": sha(directory/"versions"/VERSION/"manifest.json"),
                         "selected_cache_contexts_without_n":len(selected_without_n),
                         "verified_pooled_contexts_without_n": len(pools["verified_pooled_contexts_with_unknown_n"])}
        assert actually_pooled_without_n == selected_without_n and pools["updated_caches"] == proj["cache_files"]
    manifest = {"schema_version": 1, "version": VERSION, "paired_release": BASE_RELEASE,
                "paired_extractions_sha256": sha(source), "articles": len({r["pmid"] for r in records.values()}),
                "contexts": len(records), "field_rows": inputs, "counts": dict(stats), "sources": scopes,
                "files": [{"path": name, "sha256": sha(BATCH/name)} for name in files],
                "fallback": "Luna (ChatGPT) for unresolved items", "new_model_calls": 0}
    write(BATCH/"manifest.json", manifest)
    print(json.dumps({k: manifest[k] for k in ("articles", "contexts", "counts", "sources")}, indent=2))


if __name__ == "__main__":
    verify()
