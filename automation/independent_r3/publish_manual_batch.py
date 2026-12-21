"""Publish a manual R3 batch workbook and its source, model and cost provenance."""
import argparse
import hashlib
import json
import shutil
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path


def read(path):
    return json.loads(path.read_bytes())


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def publish(run, batch, workbook, output):
    sources = read(batch / "source_index.json")
    previous = set(read(batch / "receipts_before.json"))
    catalog = read(batch / "catalog.json")
    by_model = defaultdict(list)
    for path in sorted((run / "receipts").glob("*.json")):
        if path.name not in previous and path.name.partition("-")[0] in sources:
            receipt = read(path)
            if receipt.get("reasoning_effort_requested") != "xhigh" or receipt["status"] == "prepared":
                raise ValueError("Unresolved gateway attempt: " + path.stem)
            by_model[receipt["model_requested"]].append(receipt)
    if set(by_model) != set(catalog["selected"].values()):
        raise ValueError("The batch's billed models differ from the selected catalog entries")
    costs = {}
    for model, receipts in by_model.items():
        amounts = [r["gateway_cost_usd"]["total"] for r in receipts]
        costs[model] = {
            "requests": len(receipts),
            "reported_cost_usd": str(sum(Decimal(str(a)) for a in amounts if a is not None)),
            "requests_without_reported_cost": amounts.count(None),
            "request_keys": [r["request_key"] for r in receipts],
        }
    decisions = Counter()
    articles = {}
    for pmid, source in sources.items():
        pair_dir = run / "results" / pmid
        pair = read(pair_dir / "paired.json")
        main = [f["sha256"] for f in pair["source_files"] if f["component"] == "article"]
        if (pair["pmid"] != pmid or main != [source["sha256"]] or
                digest(run / "articles" / pmid / "manifest.json") != pair["source_manifest_sha256"]):
            raise ValueError("Unverified reviewed source: " + pmid)
        exposures = defaultdict(dict)
        for member in pair["results"]:
            doc = read(pair_dir / member)
            lane = doc["reviewer"]
            if doc["model"] != catalog["selected"][lane]:
                raise ValueError("Unexpected model: " + pmid)
            for result in doc["assessment"]["results"]:
                context = exposures[result["context_id"]]
                if lane in context:
                    raise ValueError("Duplicate assessment: " + pmid)
                context[lane] = result["decision"]
        if len(exposures) != pair["contexts"] or any(set(r) != {"luna","haiku"} for r in exposures.values()):
            raise ValueError("Incomplete paired extraction: " + pmid)
        for item in exposures.values():
            decisions[item["luna"] + "/" + item["haiku"]] += 1
        articles[pmid] = {"pages": source["pages"], "reviewed_pdf_sha256": source["sha256"],
                          "contexts": sorted(exposures), "source_manifest_sha256": pair["source_manifest_sha256"]}
    output.mkdir(parents=True, exist_ok=True)
    dest = output / workbook.name
    if workbook.resolve() != dest.resolve():
        shutil.copyfile(workbook, dest)
    files = [dest]
    notes = batch / "interpretations.json"
    if notes.is_file():
        context_ids = {cid for article in articles.values() for cid in article["contexts"]}
        if not set(read(notes)) <= context_ids:
            raise ValueError("An interpretation refers to a context outside this batch")
        published_notes = output / notes.name
        shutil.copyfile(notes, published_notes)
        files.append(published_notes)
    manifest = {"type": "Paired R3 review of manually downloaded manuscripts", "catalog": catalog,
                "reasoning_effort_requested": "xhigh", "articles": articles,
                "counts": {"articles": len(articles), "contexts": sum(decisions.values()),
                           "decisions_luna_haiku": dict(decisions)},
                "cost_by_model": costs, "files": [{"path": f.name, "sha256": digest(f)} for f in files]}
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("run", "batch", "workbook", "output"):
        parser.add_argument("--"+name, type=Path, required=True)
    args = parser.parse_args()
    publish(args.run, args.batch, args.workbook, args.output)
