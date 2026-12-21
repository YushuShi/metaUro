"""Combine signed paired R3 results, retaining all estimates, JBI responses and source locations."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import tempfile

from quantitative_completion import complete_assessment

MODELS = {"luna": "gpt-6-luna", "haiku": "claude-haiku-5-5"}


def read(path):
    return json.loads(path.read_bytes())


def verified_pair(run, article):
    """Bind both reviewers to the same article and complete comparison inventory."""
    pmid = article["pmid"]
    folder = run / "results" / pmid
    paired = read(folder / "paired.json")
    raw = (run / "articles" / pmid / "manifest.json").read_bytes()
    manifest = json.loads(raw)
    main = [f["sha256"] for f in paired["source_files"] if f["component"] == "article"]
    if (paired["pmid"] != pmid or str(manifest["pmid"]) != pmid or
            hashlib.sha256(raw).hexdigest() != paired["source_manifest_sha256"] or
            main != [manifest["article"]["sha256"]]):
        raise ValueError(f"Source receipt identity mismatch for PMID {pmid}")
    decisions = {lane: {} for lane in MODELS}
    for filename in paired["results"]:
        if Path(filename).name != filename or (folder / filename).is_symlink():
            raise ValueError("Invalid review filename")
        doc = read(folder / filename)
        lane = doc["reviewer"]
        if (doc["pmid"] != pmid or doc["assessment"].get("pmid", pmid) != pmid or
                lane not in MODELS or doc["model"] != MODELS[lane]):
            raise ValueError(f"Reviewer identity mismatch for PMID {pmid}")
        for row in doc["assessment"]["results"]:
            cid = row["context_id"]
            if cid in decisions[lane]:
                raise ValueError(f"Duplicate {lane} review for {cid}")
            decisions[lane][cid] = row
    expected = {c["context_id"] for c in article["contexts"]}
    if (not expected or len(expected) != len(article["contexts"]) or paired["contexts"] != len(expected)
            or any(set(by_id) != expected for by_id in decisions.values())):
        raise ValueError(f"Missing or unexpected context for PMID {pmid}")
    return paired, manifest, decisions


def assessment(row):
    result = dict(row)
    result["estimates"] = []
    for estimate in row["estimates"]:
        entry = dict(estimate)
        entry["evidence"] = {
            field: {key: value[key] for key in ("component", "location") if value.get(key)}
            for field, value in estimate.get("evidence", {}).items() if isinstance(value, dict)
        }
        result["estimates"].append(entry)
    return result


def assemble(run, output, included_pmids=None):
    total_articles = total_contexts = 0
    cohort = read(run / "cohort.json")["records"]
    with tempfile.NamedTemporaryFile("w", dir=output.parent, delete=False, encoding="utf-8") as stream:
        partial = Path(stream.name)
        try:
            for article in cohort:
                pmid = article["pmid"]
                if included_pmids is not None and pmid not in included_pmids:
                    continue
                folder = run / "results" / pmid
                if not (folder / "paired.json").is_file():
                    continue
                paired, manifest, decisions = verified_pair(run, article)
                identity = manifest.get("identity") or {}
                discrepancy = identity.get("doi_discrepancy") or {}
                container_doi = identity.get("source_container_doi")
                citation_path = run / "articles" / pmid / "source_citation.json"
                if citation_path.is_file():
                    source_citation = read(citation_path)
                    if source_citation.get("source_sha256") != manifest["article"].get("sha256"):
                        raise ValueError(f"Citation correction does not match the reviewed source for PMID {pmid}")
                    container_doi = source_citation.get("source_container_doi", container_doi)
                doi = discrepancy.get("verified_publisher_doi") or article.get("doi")
                if not doi and not container_doi:
                    doi = manifest.get("doi")
                if doi:
                    doi = doi.removeprefix("https://doi.org/")
                for context in article["contexts"]:
                    cid = context["context_id"]
                    out = {"pmid": pmid, "doi": doi, "title": article["title"],
                           **{k: context.get(k) for k in ("scope", "context_id", "exposure", "cancer", "outcome")},
                           "source_manifest_sha256": paired["source_manifest_sha256"], "models": MODELS}
                    if discrepancy:
                        out["r2_doi"] = article.get("doi")
                    if container_doi:
                        out["source_container_doi"] = container_doi
                    for lane, prior in (("luna", "Sol"), ("haiku", "Claude")):
                        baseline = context["r2_baseline_by_track"].get(prior) or {}
                        out[lane] = {"r2_jbi_grade": (baseline.get("jbi") or {}).get("grade"),
                                     **assessment(complete_assessment(pmid, decisions[lane][cid]))}
                    stream.write(json.dumps(out, ensure_ascii=False, allow_nan=False, separators=(",", ":"))+"\n")
                    total_contexts += 1
                total_articles += 1
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            partial.unlink(missing_ok=True)
            raise
    os.replace(partial, output)
    return total_articles, total_contexts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    destination = args.output or args.run / "paired_extractions.jsonl"
    n, contexts = assemble(args.run, destination)
    print(f"{n} paired articles, {contexts} complete context pairs")
