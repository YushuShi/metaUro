"""Export completed independent reviews and a cost ledger from a local metaUro R3 run."""
import argparse
import csv
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import shutil


def read_json(path):
    return json.loads(path.read_bytes())


def save_json(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def save_csv(path, fields, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def export(run, destination):
    from assemble_extractions import assemble

    summary = read_json(run / "run_summary.json")
    status_rows = read_csv(run / "article_status.csv")
    contexts = read_csv(run / "field_comparison.csv")
    if len({r["pmid"] for r in status_rows}) != len(status_rows) or len(status_rows) != summary["cohort_articles"]:
        raise ValueError("The article inventory disagrees with the cohort")
    paired = {r["pmid"] for r in status_rows if r["paired_review_status"] == "paired"}
    if len(paired) != summary["paired_articles"] or len(contexts) != summary["paired_contexts"]:
        raise ValueError("The live review advanced during export. Refresh the summary and retry.")
    destination.mkdir(parents=True, exist_ok=True)
    combined = destination / "paired_extractions.jsonl"
    if assemble(run, combined, included_pmids=paired) != (len(paired), len(contexts)):
        raise ValueError("The full assessments disagree with the comparison table")
    assessments = {}
    for line in combined.read_text(encoding="utf-8").splitlines():
        result = json.loads(line)
        assessments[(result["pmid"], result["context_id"])] = result
    if (set(assessments) != {(r["pmid"], r["context_id"]) for r in contexts}
            or {pmid for pmid, _ in assessments} != paired):
        raise ValueError("The paired article identifiers or exposure contexts disagree")

    status_fields = ["pmid", "title", "r2_reason", "contexts", "current_stage", "source_format",
                     "supplement_status", "supplement_audit", "paired_review_status", "source_files_deleted"]
    checks = run / "retrieval_checks.json"
    if checks.is_file():
        status_fields.extend(["publication_language", "full_text_format_check", "retrieval_url", "retrieval_url_type"])
        if not set(status_fields).issubset(status_rows[0]):
            raise ValueError("Refresh the article status before exporting retrieval checks")
    save_csv(destination / "article_status.csv", status_fields, status_rows)
    cohort = []
    source_cohort = read_json(run / "cohort.json")["records"]
    for record in source_cohort:
        article = {k: record.get(k) for k in ("pmid", "title", "doi", "pmcid", "first_author_surname")}
        article["contexts"] = []
        for item in record["contexts"]:
            context = {k: item.get(k) for k in ("context_id", "scope", "exposure", "cancer", "outcome")}
            tracks = {}
            for lane, track in item["r2_baseline_by_track"].items():
                if track:
                    tracks[lane] = {k: track.get(k) for k in ("eligibility", "missing_key_fields", "invalid_key_fields")}
                    tracks[lane]["jbi"] = {"grade": (track.get("jbi") or {}).get("grade")}
            context["r2_baseline_by_track"] = tracks
            article["contexts"].append(context)
        cohort.append(article)
    if {r["pmid"] for r in cohort} != {r["pmid"] for r in status_rows}:
        raise ValueError("The baseline eligibility records disagree with the article inventory")
    save_json(destination / "cohort.json", {"records": cohort})
    for row in contexts:
        result = assessments[(row["pmid"], row["context_id"])]
        for lane in ("luna", "haiku"):
            primary = next((e for e in result[lane]["estimates"] if e.get("primary")), {})
            for field in [k for k in row if k.startswith(lane + "_") and k.endswith("_source")]:
                name = field[len(lane) + 1:-len("_source")]
                loc = primary.get("evidence", {}).get(name, {})
                row[field] = " | ".join(str(loc[k]) for k in ("component", "location") if loc.get(k))
    save_csv(destination / "field_comparison.csv", list(contexts[0]), contexts)

    source_checks = {}
    for pmid in sorted(paired, key=int):
        review = read_json(run / "results" / pmid / "paired.json")
        if not review["downloaded_components_deleted"] or review["pmid"] != pmid:
            raise ValueError(f"Source cleanup or article identity was not verified for {pmid}")
        manifest_path = run / "articles" / pmid / "manifest.json"
        if digest(manifest_path) != review["source_manifest_sha256"]:
            raise ValueError(f"The article manifest changed after the paired review for PMID {pmid}")
        manifest = read_json(manifest_path)
        main = [f["sha256"] for f in review["source_files"] if f["component"] == "article"]
        if main != [manifest["article"].get("sha256")]:
            raise ValueError(f"The current primary source disagrees with the paired review for {pmid}")
        extras = {"additional run-owned download", "publisher_page"}
        source_checks[pmid] = {"source_manifest_sha256": review["source_manifest_sha256"],
                               "components": [{key: s[key] for key in ("component", "sha256")}
                                              for s in review["source_files"] if s["component"] not in extras]}
        discrepancy = (manifest.get("identity") or {}).get("doi_discrepancy")
        if discrepancy:
            source_checks[pmid]["doi_discrepancy"] = {
                key: discrepancy[key] for key in ("baseline_doi", "verified_publisher_doi", "resolution")
                if key in discrepancy
            }
    save_json(destination / "reviewed_source_checksums.json", source_checks)
    shutil.copyfile(run / "run_summary.json", destination / "run_summary.json")
    if read_json(destination / "run_summary.json") != summary:
        raise ValueError("The run summary advanced during export")
    shutil.copyfile(run / "comparison_summary.txt", destination / "comparison_summary.txt")
    ledger = []
    for source in sorted((run / "receipts").glob("*.json")):
        receipt = read_json(source)
        if not (receipt.get("request_key") and receipt.get("model_requested")):
            continue
        amount = receipt.get("gateway_cost_usd") or {}
        usage = receipt.get("usage") or {}
        ledger.append({**{k: receipt.get(k) for k in ("request_key", "model_requested", "started_at_utc",
                                                      "finished_at_utc", "status", "http_status",
                                                      "reasoning_effort_requested", "reasoning_effort_reported")},
                       "input_tokens": usage.get("input_tokens"), "output_tokens": usage.get("output_tokens"),
                       "gateway_total_usd": amount.get("total")})
    for model, roll in summary["cost_by_model"].items():
        rows = [r for r in ledger if r["model_requested"] == model]
        total = sum((Decimal(str(r["gateway_total_usd"])) for r in rows if r["gateway_total_usd"] is not None), Decimal(0))
        if len(rows) != roll["calls"] or total != Decimal(roll["reported_cost_usd"]):
            raise ValueError("The cost ledger advanced during export. Refresh and retry.")
    save_csv(destination / "cost_ledger.csv", list(ledger[0]), ledger)
    source_selection = read_json(run / "provenance.json")
    baseline = read_json(run / "baseline_r3_coverage.json")
    save_json(destination / "baseline_r3_coverage.json", baseline)
    files = ["article_status.csv", "paired_extractions.jsonl", "field_comparison.csv", "reviewed_source_checksums.json",
             "run_summary.json", "comparison_summary.txt", "cost_ledger.csv", "baseline_r3_coverage.json", "cohort.json"]
    if checks.is_file():
        shutil.copyfile(checks, destination / checks.name)
        files.append(checks.name)
    manifest = {"schema_version": 1, "baseline_release": source_selection["inputs"]["pinned_V2_commit"],
                "coverage_status": "complete" if len(paired) == summary["cohort_articles"] else "partial",
                "selected_articles": summary["cohort_articles"], "selected_contexts": summary["cohort_contexts"],
                "paired_articles": len(paired), "paired_contexts": len(contexts),
                "quantitative_completion": summary["quantitative_completion"],
                "models": {"luna": "gpt-6-luna", "haiku": "claude-haiku-5-5"}, "requested_effort": "xhigh",
                "type": "independent full-text reviews", "selection": source_selection["selection"],
                "files": [{"path": name, "sha256": digest(destination / name)} for name in files]}
    save_json(destination / "manifest.json", manifest)
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    opts = parser.parse_args()
    manifest = export(opts.run, opts.output)
    print(f'Exported {manifest["paired_articles"]} paired articles covering {manifest["paired_contexts"]} contexts.')
