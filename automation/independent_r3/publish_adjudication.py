"""Install the adjudicated journal R3 evidence in metaUro's active caches."""
import argparse
from collections import Counter, defaultdict
from copy import deepcopy
import hashlib
import json
import math
import re
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from automation.sync_sources import allowed, read, sha, write, load_overlay, assembled_source
from apply_adjudication import RATIO

VERSION = "r3-adjudicated-2026-12-07"
BATCH = ROOT / "updates/independent_r3/2026-12-07-adjudicated"
SCOPES = {"metaPee": "combined/effective_results.json", "MetaVir": "combined/final_screening.json"}
BASE_RELEASE = "a1d03d808666997d54371de54429762367564535"
ORIGIN = {"MetaVir": "63e01278ef5f1cf3a7b80cbd211847d3acc6a64b96978b1c2e813f3e212c4448",
          "metaPee": "9963aac57c20ad0fd09ebf91b2231ebed279303ecbf9da2e13e4a6f946b59212"}


def slug(value):
    return re.sub(r"[^a-z0-9]+", "_", str(value or "").lower()).strip("_")


def display_measurement(estimate):
    value = str(estimate.get("exposure_measurement") or "").lower()
    if re.search(r"\b(?:supplements?|supplementation|randomi[sz]ed|placebo|capsules?)\b", value):
        return "supplement"
    if re.search(r"\b(?:serum|plasma|biospecimen|blood|toenail|adipose|erythrocyte|urine)\b", value):
        return "human_biospecimen"
    if re.search(r"\b(?:diet|dietary|questionnaire|ffq|recall|consumption|intake|food|beverage)\b", value):
        return "dietary_intake"
    return "unclear"


def numeric_p(value):
    try:
        result = float(value)
        return result if 0 <= result <= 1 else None
    except (TypeError, ValueError):
        return None


def metadata(record, prior):
    date = prior.get("published_date") or prior.get("publication_date")
    year = re.search(r"\b(?:18|19|20)\d{2}\b", str(date or ""))
    authors = prior.get("authors") or []
    first = authors[0] if isinstance(authors, list) and authors else str(authors or "").split(",")[0]
    name = first or record["title"].split(":", 1)[0].rstrip(".")
    pmid = record["pmid"]
    return {"Study": f"{name} ({year[0] if year else 'year unavailable'}) [PMID: {pmid}]",
            "Title": record["title"], "Reference": record["title"], "PMID": pmid,
            "PMCID": prior.get("pmcid") or "", "Year": year[0] if year else None,
            "publication_date": date, "Journal": prior.get("journal"),
            "Authors": ", ".join(authors) if isinstance(authors, list) else authors,
            "Link": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"}


def quality(record):
    jbi = record.get("jbi") or {}
    return {"design": jbi.get("design"), "grade": jbi.get("grade"),
            "score_percent": jbi.get("score_percent"),
            "answers": {f"q{i}": item["answer"] for i, item in enumerate(jbi.get("items") or (), 1)}}


def native_row(record, prior, prior_row):
    estimate = record["estimates"][0]
    measure = RATIO.get(str(estimate.get("effect_type") or "").lower(), estimate.get("effect_type"))
    point, lower, upper = (estimate.get(k) for k in ("effect_size", "ci_lower", "ci_upper"))
    contrast = str(estimate.get("contrast") or "")
    a, _, b = re.split(r"(\s+(?:vs\.?|versus|compared with|compared to)\s+)", contrast.lower(), maxsplit=1) if re.search(
        r"\s+(?:vs\.?|versus|compared with|compared to)\s+", contrast.lower()) else ("", "", "")
    invert = bool(record["poolable"] and re.search(r"\b(?:lowest|lower|never|non-drinkers?|non-users?|q1)\b", a)
                  and re.search(r"\b(?:highest|higher|ever|users|drinkers|q[45])\b", b)
                  and not re.search(r"\b(?:lowest|lower|never|non-drinkers?|non-users?|q1)\b", b))
    if invert:
        point, lower, upper = 1/point, 1/upper, 1/lower
    se = estimate["standard_error"]
    level = estimate.get("ci_level")
    if record["poolable"] and level != 95:
        from statistics import NormalDist
        margin = NormalDist().inv_cdf(.975) * se
        lower, upper = math.exp(math.log(point)-margin), math.exp(math.log(point)+margin)
    jbi = quality(record)
    poolable = record["poolable"]
    cid = record["context_id"]
    # Reuse identifiers, cohorts and population identity from the same existing
    # native context. Quantitative fields and eligibility use the R3 decision.
    row = {key: prior_row[key] for key in (
        "cohort_names", "cohort_metadata", "Cohort Name", "publication_date_precision",
        "independent_population_id", "original_source_effect_id", "ethnicity_basis",
    ) if key in prior_row}
    if prior.get("cohort_names") and not row.get("cohort_names"):
        row["cohort_names"] = prior["cohort_names"]
    effect_id = str(prior_row.get("Effect ID") or "journal-r3:"+hashlib.sha256(cid.encode()).hexdigest()[:24])
    row.update(metadata(record, prior), **{
        "Effect ID": effect_id, "Record ID": prior_row.get("Record ID") or effect_id, "context_id": cid,
        "Screening Record ID": cid, "Direct Exposure": record["exposure"], "direct_exposure": record["exposure"],
        "Displayed Exposure": record["exposure"], "Direct Disease": record["cancer"],
        "Displayed Disease": record["cancer"], "Effect Type": measure, "Effect Size": point,
        "Lower CI": lower, "Upper CI": upper, "SE": se, "Sample Size": estimate.get("total_n"),
        "Cases": estimate.get("cases"), "Estimated Cases": None, "P Value": numeric_p(estimate.get("p_value")),
        "r3_effect_p_value": estimate.get("p_value"), "r3_p_value_method": estimate.get("p_value_method"),
        "Original Effect Type": estimate.get("effect_type"), "Original Effect Size": estimate.get("effect_size"),
        "Original Lower CI": estimate.get("ci_lower"), "Original Upper CI": estimate.get("ci_upper"),
        "Original CI Level": level, "effect_inverted": invert, "inversion_applied": invert,
        "Population": estimate.get("population"), "Gender": prior_row.get("Gender"),
        "Design": jbi["design"], "JBI": jbi["answers"], "Quality Score": jbi["grade"], "Quality %": jbi["score_percent"],
        "Continent": prior_row.get("Continent"), "Ethnicity": prior_row.get("Ethnicity"),
        "exposure_measurement_type": display_measurement(estimate),
        "exposure_measurement_supporting_text": estimate.get("exposure_measurement"),
        "comparison_type": contrast, "adjusted_model": estimate.get("adjustment"),
        "effect_is_adjusted": bool(estimate.get("adjustment") and not re.match(r"unadjusted|crude", estimate["adjustment"], re.I)),
        "pool_in_parent_meta_analysis": True, "pool_in_disease_parent_meta_analysis": True,
        "Primary Estimate": poolable, "policy_poolable": poolable, "scientific_pooling_eligible": poolable,
        "r3_wald_poolable": poolable, "display_only": not poolable,
        "display_only_reason": None if poolable else "The adjudicated record remains eligible for display.",
        "final_status": "INCLUDE_META" if poolable else "ELIGIBLE_NOT_POOLABLE",
        "meta_analysis_status": "INCLUDE_META" if poolable else "ELIGIBLE_NOT_POOLABLE",
        "canonical_track": "combined", "combined_source": "adjudicated_journal_r3",
        "requires_key_review": False, "key_comparison_pending": False, "r3_human_review_pending": bool(record["human_review_rows"]),
        "evidence_revision": VERSION, "source_review_id": cid,
        "combined_source_extraction": {**estimate, "comparison_type": contrast, "ci_confidence_level": level},
    })
    return row


def update_screening(old, records, source):
    loaded = {row["context_id"]: row for row in old["results"]}
    for cid, result in records.items():
        prior = loaded.get(cid, {})
        estimate = result["estimates"][0] if result["estimates"] else None
        status = "EXCLUDE" if result["decision"] == "EXCLUDE" else "INCLUDE_META" if result["poolable"] else "ELIGIBLE_NOT_POOLABLE"
        extract = ({**estimate, "comparison_type": estimate.get("contrast"), "ci_confidence_level": estimate.get("ci_level")}
                   if estimate is not None else None)
        loaded[cid] = {**prior, "context_id": cid, "pmid": result["pmid"], "exposure": result["exposure"],
                       "cancer": result["cancer"], "title": result["title"],
                       "eligibility": result["decision"], "final_status": status, "exclusion_code": result.get("exclusion_code"),
                       "reason": result["reason"], "extraction": extract, "jbi": quality(result) if estimate else None,
                       "additional_extractions": result["estimates"][1:], "Primary Estimate": status == "INCLUDE_META",
                       "display_only": status == "ELIGIBLE_NOT_POOLABLE", "evidence_revision": VERSION,
                       "combined_source": "adjudicated_journal_r3", "source_review_id": cid,
                       "r3_human_review_pending": bool(result["human_review_rows"])}
    packet = {**old, "results": list(loaded.values()), "evidence_revision": VERSION}
    if "counts" in old:
        counts = dict(old["counts"])
        counts.update(Counter(r["final_status"] for r in loaded.values()))
        packet["counts"] = counts
    return packet


def valid_path(path, source):
    return (allowed(str(path)) and path.name != "manifest.json" and "_incidence_true_" in path.name
            and path.suffix == ".json" and "sample_size" not in path.parts
            and "chatgpt" not in path.parts and "_archive" not in path.parts
            and (path.parts[0] in ("Subexposure_results", "Cached_results") or
                 path.parts[0] == "combined" and ("subexposure_views" in path.parts or len(path.parts) in (3, 4))))


def screen_record_id(row):
    return str(row.get("context_id") or row.get("Screening Record ID") or "").split("::", 1)[0]


def base_screen_manifest(source):
    index = read(ROOT / "updates/manifest.json")
    manifest = load_overlay(ROOT, source)
    if manifest.get("r3_adjudication"):
        path = manifest["r3_adjudication"]["base_overlay"]
        if sha(ROOT/"updates"/path) != ORIGIN[source]:
            raise ValueError("The adjudication base source manifest changed")
        manifest = read(ROOT/"updates"/path)
        # The generation used for inputs must be the release's base evidence.
        index["sources"][source] = {"manifest": path, "sha256": ORIGIN[source]}
        save_index = index
    else:
        if index["sources"][source]["sha256"] != ORIGIN[source]:
            raise ValueError("The source generation differs from the reviewed R3 selection")
        save_index = None
    return manifest, index["sources"][source]["manifest"], save_index


def revise(source):
    records = {r["context_id"]: r for line in (BATCH/"adjudicated_extractions.jsonl").read_text().splitlines()
               if (r := json.loads(line))["scope"] == source}
    manifest, previous_manifest, restore = base_screen_manifest(source)
    if restore:
        raise ValueError("Generate a new version from the recorded base before replacing an installed R3 release")
    assembled = assembled_source(ROOT, source)
    stage = ROOT/"updates"/source/"versions"/VERSION/"files"
    old = read(assembled/SCOPES[source])
    prior = {r["context_id"]: r for r in old["results"]}
    if source == "MetaVir":
        build_id = read(assembled/"combined/_merge_manifest.json")["build_id"]
    else:
        build_id = None
    scope_rows = defaultdict(dict)
    for cid, record in records.items():
        scope_rows[(slug(record["exposure"]), slug(record["cancer"]))][cid] = record
    hierarchy = read(assembled/"data/exposure_hierarchy.json", {})
    sys.path[:0] = [str(ROOT/"runtime_code"/source), str(assembled)]
    from scripts import subexposure_policy
    from runtime_code.r3_pooling import sample_size_eligible
    from scripts.subexposure_policy import eligible_for_selection
    def eligible(row):
        if row.get("r3_wald_poolable") and not row.get("Sample Size"):
            return sample_size_eligible(row) and row.get("policy_poolable") is True
        return eligible_for_selection(row)

    recognized = set()
    rows_written = Counter()
    candidates = {p.relative_to(assembled) for top in ("Subexposure_results", "Cached_results", "combined")
                  for p in (assembled/top).glob("**/*_incidence_true_*.json") if valid_path(p.relative_to(assembled), source)}
    # Add standard default-cache cells for newly poolable exposure and disease pairs.
    for (exposure, disease), relevant in scope_rows.items():
        if not any(r.get("poolable") for r in relevant.values()):
            continue
        for mode in ("no", "yes"):
            cache = (Path("Subexposure_results")/mode if source == "MetaVir" else
                     Path("combined/provisional_ui/subexposure_views")/mode/"Cached_results")
            for tag in ("all", "core"):
                candidates.add(cache/exposure/f"{disease}_incidence_true_{tag}.json")
    for relative in sorted(candidates):
        packet = read(assembled/relative)
        stem = relative.name.partition("_incidence_true_")[0]
        direct = scope_rows.get((relative.parent.name, stem.removesuffix("_excluding_aggressive")))
        # Missing native cells are introduced only by direct, poolable evidence.
        if not packet:
            if not direct:
                continue
            example = next(iter(direct.values()))
            packet = {"disease": example["cancer"], "cancer": example["cancer"], "exposure": example["exposure"],
                      "endpoint": "Incidence", "outcome": "Incidence", "canonical_track": "combined",
                      "studies": [], "screening_stats": {}}
            if build_id:
                packet["combined_projection"] = {"build_id": build_id}
        saved = packet.get("studies")
        if not isinstance(saved, list) or packet.get("canonical_track") not in (None, "combined"):
            continue
        disease = packet.get("disease") or packet.get("cancer")
        exposure = packet.get("exposure")
        if not disease or not exposure:
            continue
        mode = "yes" if "yes" in relative.parts else "no"
        allowed_children = {slug(child) for child in subexposure_policy.descendants(exposure, hierarchy)} if mode == "yes" else set()
        edited = dict(direct or {})
        if "_excluding_aggressive_" in relative.name:
            edited = {}  # The native comparison membership already records the specific endpoint.
        if mode == "yes" and "_excluding_aggressive_" not in relative.name:
            for child in allowed_children:
                edited.update(scope_rows.get((child, stem), {}))
        seeds, unaffected = {}, []
        for row in saved:
            cid = screen_record_id(row)
            if cid in records:
                # An existing native cell is the authority for its inherited endpoint.
                edited[cid] = records[cid]
                if row.get("Primary Estimate") or cid not in seeds:
                    seeds[cid] = row
            else:
                unaffected.append(row)
        if not edited:
            continue
        additions = []
        for cid, record in edited.items():
            if record["decision"] != "INCLUDE":
                recognized.add(cid)
                continue
            row = native_row(record, prior.get(cid, {}), seeds.get(cid, {}))
            recognized.add(cid)
            additions.append(row)
        if not additions and len(unaffected) == len(saved):
            continue
        groups = defaultdict(list)
        for row in [*unaffected, *additions]:
            group = row.get("Direct Exposure") or row.get("direct_exposure") or exposure
            groups[group].append(row)
        projected = subexposure_policy.project_rows(groups, exposure, hierarchy, include=(mode == "yes"), eligible=eligible)
        # Do not rewrite unaffected legacy evidence or its exclusions. Refresh
        # selection only for changed PMIDs where inheritance could double-count.
        chosen = {subexposure_policy.row_identity(r, r["subexposure_source"]): r for r in projected}
        changed_pmids = {r["pmid"] for r in edited.values()}
        def selection(row):
            if str(row.get("PMID")) not in changed_pmids:
                return row
            group = row.get("Direct Exposure") or row.get("direct_exposure") or exposure
            selected = chosen.get(subexposure_policy.row_identity(row, group))
            if selected:
                row = {**row, **{k: v for k, v in selected.items() if k.startswith("subexposure_") or k == "Displayed Exposure"}}
            elif row.get("evidence_revision") == VERSION:
                row = {**row, "subexposure_pooling_selected": False}
            return row
        merged = [selection(row) for row in [*unaffected, *additions]]
        digest_before = [r.get("Effect ID") for r in saved]
        packet.update(studies=merged, evidence_revision=VERSION)
        packet["screening_stats"] = {**(packet.get("screening_stats") or {}), "extracted": len(merged)}
        # The release calculation step refreshes the pooled data and diagnostics.
        packet["r3_cache_counts"] = {"before": len(saved), "after": len(merged),
                                      "before_distinct_effect_ids": len(set(digest_before))}
        write(stage/relative, packet)
        rows_written["cache_files"] += 1
        rows_written["cache_r3_rows"] += len(additions)
    write(stage/SCOPES[source], update_screening(old, records, source))
    rows_written["contexts"] = len(records)
    rows_written["contexts_routed_to_caches"] = len(recognized)
    write(BATCH/f"projection_{source}.json", {**rows_written, "contexts_without_cache_cell": sorted(set(records)-recognized)})
    print(source, dict(rows_written), flush=True)


def install(source):
    old, previous, restore = base_screen_manifest(source)
    stage = ROOT/"updates"/source/"versions"/VERSION/"files"
    files = deepcopy(old["files"])
    for path in stage.rglob("*"):
        if path.is_file():
            relative = str(path.relative_to(stage))
            if not allowed(relative):
                raise ValueError(f"Unexpected generated cache: {relative}")
            original = ROOT/"sources"/source/relative
            files[relative] = {"sha256":sha(path), "stored_path":str(path.relative_to(ROOT/"updates"/source)),
                               "original_sha256":sha(original) if original.is_file() else None,
                               "source_commit":BASE_RELEASE, "run_id":VERSION}
    journal_contexts = {r["context_id"] for line in (BATCH/"adjudicated_extractions.jsonl").read_text().splitlines()
                        if (r := json.loads(line))["scope"] == source}
    preprints = read(ROOT/"updates/preprint_recovery/active_manifest.json", {})
    superseded = {r["review_context_id"] for r in preprints.get("contexts", [])
                  if r.get("selector", {}).get("source_repo") == source and r.get("review_context_id") in journal_contexts}
    manifest = {**old, "files":files, "kind":"scientific_correction", "run_id":VERSION,
                "new_search_performed":False, "new_screening_performed":False,
                "r3_adjudication":{"base_overlay":previous, "sha256":sha(BATCH/"adjudicated_extractions.jsonl"),
                                    "superseded_preprint_context_ids":sorted(superseded)}}
    path = stage.parent/"manifest.json"
    write(path, manifest)
    index = read(ROOT/"updates/manifest.json")
    index["sources"][source] = {"manifest":str(path.relative_to(ROOT/"updates")), "sha256":sha(path)}
    write(ROOT/"updates/manifest.json", index)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=["revise", "install"])
    parser.add_argument("source", choices=list(SCOPES))
    args = parser.parse_args()
    {"revise":revise, "install":install}[args.step](args.source)
