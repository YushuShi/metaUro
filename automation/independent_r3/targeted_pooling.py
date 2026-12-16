"""Apply the three December 15 pooling decisions to previously reviewed evidence.

The original reviews, exposure contrasts, identifiers and estimates remain intact.
These changes are eligibility corrections and do not create new R3 reviews.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
from statistics import NormalDist

from automation.sync_sources import read, sha, write


@dataclass(frozen=True)
class Decision:
    context: str
    effect_id: str
    measure: str
    estimate: float
    lower: float
    upper: float
    n: int | None
    grade: str
    reason: str

    @property
    def pmid(self):
        return self.context.split("|")[0]

    @property
    def cell(self):
        return "/".join(x.lower().replace(" ", "_").replace("-", "_")
                        for x in self.context.split("|")[1:])


DECISIONS = {
    "metaPee": (
        Decision("12670522|Iron|Kidney and renal pelvis cancer", "combined:de18789331f96889c0eb",
                 "OR", 1.12, .24, 5.17, 72, "Moderate",
                 "Use the adjusted serum iron estimate from the existing Astra full-text adjudication. "
                 "It supersedes the initial disagreement about the availability of a target estimate."),
        Decision("41914981|Anti-inflammatory diet|Bladder cancer", "combined:b14eff684614e6e04a52",
                 "HR", .74, .61, .89, 79292, "Good",
                 "Use the adjudicated overall Q4 versus Q1 estimate for the dietary index. "
                 "The confirmed dietary classification resolves the earlier ambiguity."),
    ),
    "MetaVir": (
        Decision("26047130|Vitamin D|Prostate cancer", "26047130:cfc87de11c360368",
                 "OR", 1.53, .70, 3.45, None, "Moderate",
                 "Use the human-corrected Table 1 vitamin D odds ratio and its 95% confidence interval. "
                 "The unresolved analyzed sample size remains unknown and is unnecessary for inverse-variance pooling."),
    ),
}
SCREENING = {
    "metaPee": ("combined/effective_results.json", "combined/provisional_ui/effective_results.json"),
    "MetaVir": ("combined/final_screening.json", "combined/provisional_ui/effective_screening.json"),
}
MODES = ("no", "yes")


def _mode(source, mode):
    return (f"combined/provisional_ui/subexposure_views/{mode}/Cached_results"
            if source == "metaPee" else f"Subexposure_results/{mode}")


def _cells(source, decision):
    """Only existing combined analyses, preserving the original disease membership."""
    roots = ["combined", *(_mode(source, m) for m in MODES)]
    if source == "metaPee":
        roots.append("combined/provisional_ui")
        for mode in MODES:
            yield f"{_mode(source, mode)}/_disease_scope_sources/{decision.cell}_incidence_true_core.json"
    for root in roots:
        for suffix in ("core", "all"):
            yield f"{root}/{decision.cell}_incidence_true_{suffix}.json"
            if source == "MetaVir":
                yield f"{root}/{decision.cell}_excluding_aggressive_incidence_true_{suffix}.json"


def _one(rows, decision):
    hits = [r for r in rows if r.get("context_id") == decision.context]
    if len(hits) != 1:
        raise ValueError(f"Expected exactly one existing comparison for {decision.context}, found {len(hits)}")
    return hits[0]


def _validate(row, decision, screening):
    if screening:
        e = row["extraction"]
        actual = tuple(e.get(k) for k in ("effect_type", "effect_size", "ci_lower", "ci_upper", "total_n"))
        grade = row["jbi"]["grade"]
        if row.get("eligibility") != "INCLUDE" or str(row.get("pmid")) != decision.pmid:
            raise ValueError(f"Eligibility or PMID changed for {decision.context}")
    else:
        actual = tuple(row.get(k) for k in ("Effect Type", "Effect Size", "Lower CI", "Upper CI", "Sample Size"))
        grade = row.get("Quality Score")
        if row.get("Effect ID") != decision.effect_id or str(row.get("PMID")) != decision.pmid:
            raise ValueError(f"Estimate identity changed for {decision.context}")
        se = math.log(decision.upper / decision.lower) / (2 * NormalDist().inv_cdf(.975))
        if not math.isclose(float(row["SE"]), se, rel_tol=3e-5):
            raise ValueError(f"Saved standard error disagrees with the 95% CI for {decision.context}")
    if actual != (decision.measure, decision.estimate, decision.lower, decision.upper, decision.n) or grade != decision.grade:
        raise ValueError(f"Saved values changed for {decision.context}: {actual}, {grade}")
    if any(row.get(k) is True for k in ("requires_key_review", "manual_review_pending",
           "disease_hierarchy_source_context_excluded", "disease_hierarchy_parent_context_excluded",
           "cohort_latest_excluded")) or row.get("disease_scope_pooling_selected") is False:
        raise ValueError(f"Unexpected competing review, scope or cohort exclusion for {decision.context}")
    if decision.pmid == "26047130" and (row.get("human_adjudication") or {}).get("review_id") != "metaVir-0331":
        raise ValueError("The Table 1 human decision changed")


def _accept(row, decision, version, *, screening=False):
    _validate(row, decision, screening)
    if row.get("final_status") != "ELIGIBLE_NOT_POOLABLE":
        raise ValueError(f"Unexpected pre-correction status for {decision.context}")
    updates = {
        "final_status": "INCLUDE_META", "Primary Estimate": True,
        "policy_poolable": True, "scientific_pooling_eligible": True, "display_only": False,
        "evidence_revision": version, "poolability_reason": decision.reason,
    }
    if screening:
        updates.update(needs_full_text=False, full_text_eligible=False, combined_numeric_resolved=True,
                       exclusion_code=None, missing_key_fields=["total_n"] if decision.n is None else [],
                       invalid_key_fields=[], parallel_r3_gate_reasons=[])
        if row.get("full_text_status") == "ELIGIBLE_NOT_POOLABLE":
            updates["full_text_status"] = "INCLUDE_META"
        if decision.pmid == "26047130":
            updates["poolability_policy"] = {
                **row["poolability_policy"], "remaining_issues": [],
                "nonblocking_follow_up": ["total_n"], "pooling_revision": version,
            }
    else:
        updates.update(subexposure_pooling_selected=True, pool_in_parent_meta_analysis=True)
        if "disease_hierarchy_pooling_selected" in row:
            updates["disease_hierarchy_pooling_selected"] = True
    if decision.n is None:
        # This field is the runtime's existing statistical exception for valid ratios
        # with unknown N. Review provenance remains human_manual_review.
        updates["r3_wald_poolable"] = True
    for field, value in (
        ("manual_poolable", True), ("astra_fulltext_display_only", False),
        ("subexposure_pooling_selected", True), ("exposure_classification_ambiguous", False),
    ):
        if field in row:
            updates[field] = value
    removed = ("display_only_reason", "disease_hierarchy_pooling_reason",
               "subexposure_pooling_reason", "nonpoolable_status_resolution")
    previous = {key: row[key] for key in (*updates, *removed)
                if key in row and (key in removed or row[key] != updates[key])}
    for key in removed:
        row.pop(key, None)
    row.update(updates)
    row["reviewed_pooling_resolution"] = {
        "revision": version, "selected_effect_id": decision.effect_id,
        "decision": decision.reason, "previous": previous, "new_screening": False,
    }


ANTI_CONTEXT = "27693878|Anti-inflammatory diet|Bladder cancer"
ANTI_OVERALL = "combined:f5b8e6d1e0d117b79c7e"
ANTI_GROUPS = {
    ANTI_OVERALL: ("Mixed", 1355, 690, 1.97, 1.28, 3.03),
    "combined:d606f903581589c1d9ca": ("Female", 199, 95, 5.73, 1.46, 22.44),
    "combined:ba8fd1b8589ea6a957ed": ("Male", 1156, 595, 1.83, 1.14, 2.91),
}


def _anti_resolution(version):
    return {
        "revision": version, "context_id": ANTI_CONTEXT, "selected_effect_id": ANTI_OVERALL,
        "new_screening": False,
        "decision": "Select the overall DII comparison for all 1,355 participants. "
                    "The cache already inverts the published pro-inflammatory versus anti-inflammatory "
                    "odds ratio to match higher versus lower anti-inflammatory intake. "
                    "Both sex-specific estimates overlap the overall sample and remain visible only.",
        "reported_or_and_ci": [1.97, 1.28, 3.03], "pooled_or_and_ci": [1 / 1.97, 1 / 3.03, 1 / 1.28],
        "excluded_overlapping_estimates": sorted(set(ANTI_GROUPS) - {ANTI_OVERALL}),
    }


def _anti_screening(rows, version):
    hits = [r for r in rows if r.get("context_id") == ANTI_CONTEXT]
    if len(hits) != 1:
        raise ValueError("Missing overall DII comparison")
    row = hits[0]
    e = row["extraction"]
    values = tuple(e.get(k) for k in ("gender", "total_n", "cases", "effect_size", "ci_lower", "ci_upper"))
    if (row.get("final_status") != "INCLUDE_META" or e.get("needs_inversion") is not True
            or e.get("effect_type") != "OR" or values != ANTI_GROUPS[ANTI_OVERALL]):
        raise ValueError("The original overall DII contrast changed")
    row.update(evidence_revision=version, reviewed_pooling_resolution=_anti_resolution(version))


def _anti_selection(rows, version):
    hits = [r for r in rows if r.get("context_id") == ANTI_CONTEXT]
    if len(hits) != 3 or {r["Effect ID"] for r in hits} != ANTI_GROUPS.keys():
        raise ValueError("The overall and stratified DII estimates changed")
    for row in hits:
        effect_id = row["Effect ID"]
        overall = effect_id == ANTI_OVERALL
        values = tuple(row.get(k) for k in ("Gender", "Sample Size", "Cases", "Original Effect Size",
                                           "Original Lower CI", "Original Upper CI"))
        if values != ANTI_GROUPS[effect_id] or row.get("Effect Type") != "OR":
            raise ValueError(f"Unrecognized DII estimate {effect_id}")
        resolution = _anti_resolution(version)
        resolution["previous"] = {k: row[k] for k in ("Primary Estimate", "subexposure_pooling_selected",
            "disease_hierarchy_pooling_selected", "subexposure_pooling_reason",
            "disease_hierarchy_pooling_reason", "comparison_type", "comparison_group",
            "reference_group", "comparison_direction") if k in row}
        row.update(subexposure_pooling_selected=overall, evidence_revision=version,
                   reviewed_pooling_resolution=resolution)
        row["Primary Estimate"] = overall
        if "disease_hierarchy_pooling_selected" in row:
            row["disease_hierarchy_pooling_selected"] = overall
            row["disease_hierarchy_pooling_reason"] = resolution["decision"]
        if overall:
            pooled = [row[k] for k in ("Effect Size", "Lower CI", "Upper CI")]
            if (row.get("effect_inverted") is not True or row.get("policy_poolable") is not True
                    or pooled != resolution["pooled_or_and_ci"]):
                raise ValueError("Expected the saved reciprocal of the overall DII odds ratio")
            row.pop("subexposure_pooling_reason", None)
            row.update(comparison_type="Higher versus lower anti-inflammatory intake (lowest versus highest DII quartile)",
                       comparison_direction="higher_vs_lower", comparison_group="Lowest DII quartile",
                       reference_group="Highest DII quartile", inversion_applied=True)
        else:
            row["subexposure_pooling_reason"] = "The overall DII estimate already includes this subgroup."


def _path(assembled, stage, relative):
    return stage / relative if (stage / relative).is_file() else assembled / relative


def apply(source, assembled, stage, version):
    """Apply after other projections and before refreshing analyses, one source at a time."""
    assembled, stage = Path(assembled), Path(stage)
    decisions = DECISIONS[source]
    records_digest = None
    for rel in SCREENING[source]:
        packet = read(_path(assembled, stage, rel))
        for decision in decisions:
            _accept(_one(packet["results"], decision), decision, version, screening=True)
        if source == "metaPee":
            _anti_screening(packet["results"], version)
        if "counts" in packet:
            packet["counts"].update(Counter(r["final_status"] for r in packet["results"]))
        if source == "MetaVir":
            if rel == SCREENING[source][0]:
                records = {r["context_id"]: r for r in packet["results"]}
                records_digest = hashlib.sha256(json.dumps(records, sort_keys=True,
                    ensure_ascii=False, default=str).encode()).hexdigest()
                del records
            else:
                packet["authoritative_results_digest"] = records_digest
        packet["evidence_revision"] = version
        write(stage / rel, packet)
        del packet

    audit = []
    for decision in decisions:
        cells = list(_cells(source, decision))
        for rel in cells:
            packet = read(_path(assembled, stage, rel))
            if packet.get("canonical_track") != "combined":
                raise ValueError(f"Expected a combined view in {rel}")
            rows = packet["studies"]
            hit = _one(rows, decision)
            if sum(str(r.get("PMID")) == decision.pmid for r in rows) != 1:
                raise ValueError(f"Review overlapping records before changing selection in {rel}")
            _accept(hit, decision, version)
            if decision.pmid == "41914981":
                _anti_selection(rows, version)
            packet["evidence_revision"] = version
            write(stage / rel, packet)
        audit.append({"context_id": decision.context, "effect_id": decision.effect_id,
                      "reason": decision.reason, "sample_size": decision.n,
                      "before": "ELIGIBLE_NOT_POOLABLE", "after": "INCLUDE_META", "cells": cells})
    return {"source": source, "new_screening": False, "decisions": audit,
            "screening_files": list(SCREENING[source]),
            "contrast_harmonization": _anti_resolution(version) if source == "metaPee" else None}


def _fingerprint(item):
    raw = json.dumps(item["source_hashes"], indent=2, sort_keys=True, ensure_ascii=False,
                     allow_nan=False) + "\n"
    item["source_fingerprint"] = hashlib.sha256(raw.encode()).hexdigest()


def _selected(packet, decision):
    saved = _one(packet["studies"], decision)
    _validate(saved, decision, screening=False)
    if not saved.get("policy_poolable") or not saved.get("Primary Estimate"):
        raise ValueError(f"Selection missing for {decision.context}")
    selected = _one(packet["all_studies"], decision)
    if selected.get("Settings Pooling Selected") is not True or selected.get("Effect ID") != decision.effect_id:
        raise ValueError(f"The analysis engine omitted {decision.context}")
    if decision.n is None and selected.get("Sample Size") is not None:
        raise ValueError("The engine supplied an unverified sample size")
    if decision.pmid == "41914981":
        hits = [r for r in packet["all_studies"] if r.get("context_id") == ANTI_CONTEXT
                and r.get("Settings Pooling Selected") is True]
        if len(hits) != 1 or hits[0].get("Effect ID") != ANTI_OVERALL or hits[0].get("Effect Size") != 1 / 1.97:
            raise ValueError("The selected DII estimate is not the harmonized overall odds ratio")
    return sum(row.get("Settings Pooling Selected") is True for row in packet["all_studies"])


def _count(packet):
    # The engine's plot count includes overlap handling. Checkbox counts can be
    # larger when several selected rows represent one independent population.
    count = packet.get("pooled_study_count")
    if count is not None:
        if not isinstance(count, int) or not 0 <= count <= len(packet["studies"]):
            raise ValueError(f"Invalid pool count for {packet.get('exposure')}: {count}")
        return count
    # Legacy source counts predate endpoint classification and can exceed
    # the number of rows left in a particular cancer scope. Use the final
    # saved selection on each row for those older packets.
    return sum(r.get("subexposure_pooling_selected") is True
               and r.get("disease_scope_pooling_selected") is not False
               and r.get("disease_hierarchy_pooling_selected") is not False
               for r in packet["studies"])


def _effective_files(assembled, stage, root, pattern):
    return sorted({str(p.relative_to(folder / root)) for folder in (assembled, stage)
                   for p in (folder / root).glob(pattern)})


def _manifest_counts(source, assembled, stage, version, mode):
    """Count each effective direct input and each union scope once, excluding its duplicate cache."""
    root = _mode(source, mode)
    def active(name):
        return _path(assembled, stage, Path(root) / name)

    sub = read(assembled / root / "_subexposure_manifest.json")
    sub["evidence_revision"] = version
    disease = None
    if source == "metaPee":
        disease = read(assembled / root / "_disease_scope_manifest.json")
        disease.update(selected_rows=0, visible_rows=0, generated_parent_count=0, generated_file_count=0,
                       source_hashes={}, evidence_revision=version)
        for info in disease["parents"].values():
            info.update(contexts=0, selected_rows=0, visible_rows=0, files=[])
        direct = _effective_files(assembled, stage, root, "_disease_scope_sources/*/*_incidence_true_core.json")
        for name in _effective_files(assembled, stage, root, "*/*_incidence_true_core.json"):
            packet = read(active(name))
            if not packet.get("disease_hierarchy_prebuilt"):
                direct.append(name)
                continue
            info = disease["parents"][packet["disease_hierarchy_parent_key"]]
            twin = name.removesuffix("core.json") + "all.json"
            if not active(twin).is_file():
                raise ValueError(f"Missing disease cache counterpart for {name}")
            info["files"].extend([name, twin])
            info["contexts"] += 1
            info["visible_rows"] += len(packet["studies"])
            info["selected_rows"] += _count(packet)
        for info in disease["parents"].values():
            disease["generated_parent_count"] += info["contexts"]
            disease["generated_file_count"] += len(info["files"])
            disease["visible_rows"] += info["visible_rows"]
            disease["selected_rows"] += info["selected_rows"]
        disease["source_hashes"] = {name: sha(active(name)) for name in direct}
        _fingerprint(disease)
        write(stage / root / "_disease_scope_manifest.json", disease)
    else:
        # The excluding-aggressive scope is a second view of the general
        # prostate data, not a new independent source cache.
        direct = [name for name in _effective_files(assembled, stage, root, "*/*_incidence_true_all.json")
                  if "_excluding_aggressive_incidence_" not in name]
        sub["source_cache_sha256"] = {key: sha(_path(assembled, stage, key))
                                      for key in ("combined/" + name for name in direct)}
    totals = sub["counts"]
    totals["contexts" if source == "metaPee" else "scopes"] = len(direct)
    totals.update(visible_rows=0, pooling_rows=0)
    for name in direct:
        packet = read(active(name))
        totals["visible_rows"] += len(packet["studies"])
        totals["pooling_rows"] += _count(packet)
    write(stage / root / "_subexposure_manifest.json", sub)
    return disease, totals


def seal(source, assembled, stage, version):
    """Bind all recalculated cells and their direct-source hashes before indexing."""
    stage, assembled = Path(stage), Path(assembled)
    materialized = []
    for path in sorted(stage.rglob("*_incidence_true_*.json")):
        packet = read(path)
        count = _count(packet)
        if packet.get("disease_hierarchy_materialization"):
            materialized.append(path)
        if "disease_hierarchy_pooling_count" in packet:
            packet["disease_hierarchy_pooling_count"] = count
        if packet.get("subexposure_projection"):
            packet["subexposure_projection"].update(table_rows=len(packet["studies"]), pooling_rows=count)
        write(path, packet)

    # All direct files must have their final bytes before binding the parent
    # hierarchy. Parent sources are raw core files, never other parent unions.
    for path in materialized:
        packet = read(path)
        material = packet["disease_hierarchy_materialization"]
        root = path.parents[1].relative_to(stage)
        for name in material["source_hashes"]:
            direct = _path(assembled, stage, root / name)
            material["source_hashes"][name] = sha(direct)
        _fingerprint(material)
        write(path, packet)

    summaries = {mode: _manifest_counts(source, assembled, stage, version, mode) for mode in MODES}
    if source == "metaPee":
        relative = "combined/provisional_ui/manifest.json"
        manifest = read(_path(assembled, stage, relative))
        for mode, (disease, totals) in summaries.items():
            manifest["disease_parent_modes"][mode] = disease
            manifest["subexposure_modes"][mode] = totals
        for key in manifest["protected_source_hashes"]:
            if (stage / key).is_file():
                manifest["protected_source_hashes"][key] = sha(stage / key)
        manifest["evidence_revision"] = version
        write(stage / relative, manifest)
        for path in materialized:
            material = read(path)["disease_hierarchy_materialization"]
            mode = path.parents[1].parent.name
            recorded = summaries[mode][0]["source_hashes"]
            if any(recorded.get(key) != digest for key, digest in material["source_hashes"].items()):
                raise ValueError(f"Disease scope inputs differ from effective source files for {path}")


def verify(source, stage):
    """Return only estimates actually used by the recalculated analyses."""
    stage = Path(stage)
    checks = {}
    for decision in DECISIONS[source]:
        cells = {}
        for rel in _cells(source, decision):
            packet = read(stage / rel)
            cells[rel] = _selected(packet, decision)
            if packet.get("disease_hierarchy_materialization"):
                direct = f"_disease_scope_sources/{decision.cell}_incidence_true_core.json"
                hashes = packet["disease_hierarchy_materialization"]["source_hashes"]
                if hashes.get(direct) != sha((stage / rel).parents[1] / direct):
                    raise ValueError(f"Stale disease source for {rel}")
        checks[decision.context] = cells
    return checks
