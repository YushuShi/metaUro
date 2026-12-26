"""Select a published contrast within each eligible, overlapping study population.

The caller applies the native clinical and quantitative gates. Work on one
displayed outcome at a time. Never combine categories or derive a new reference
from separate confidence intervals. Numeric cutoffs require source review.
"""
from collections import defaultdict
import re


def key(text):
    return " ".join(re.findall(r"[a-z0-9]+", str(text or "").casefold()))


def sex(row):
    label = key(row.get("Gender") or row.get("sex"))
    tokens = set(label.split())
    male = bool(tokens & {"male", "males", "men"})
    female = bool(tokens & {"female", "females", "women"})
    if (male and female) or tokens & {"mixed", "both"}:
        return "both"
    if male or female:
        return "male" if male else "female"
    # "Overall" does not by itself prove the study enrolled both sexes.
    return "overall" if label == "overall" else "unspecified"


def contrast(row):
    if row.get("reviewed_contrast"):
        return row["reviewed_contrast"]
    text = key(row.get("comparison_type") or row.get("contrast"))
    if re.search(r"\b(medium|moderate|intermediate|middle)\b", text):
        return "intermediate"
    if re.search(r"\b(high(?:est)?|upper|top|largest|higher)\b.*\b(low(?:est)?|bottom|never|none|lower|zero)\b", text):
        return "extremes" if not re.search(r"\b(higher|lower)\b", text) else "categorical"
    if re.search(r"\b(extremes?|extreme quantiles|extreme quintiles)\b", text):
        return "extremes"
    # A fourth group can be intermediate in a quintile analysis. Only use
    # numeric group indices when the total number of categories is known.
    for term, count in (("tertile", 3), ("quartile", 4), ("quintile", 5), ("decile", 10)):
        if term in text and re.search(rf"\b[qtd]?{count}\b.*\b[qtd]?1\b", text):
            return "extremes"
    if re.search(r"\b(continuous|per unit|increment|per sd|linear trend)\b", text):
        return "continuous"
    return "other"


def selected(row):
    return all(row.get(k) is not False for k in (
        "subexposure_pooling_selected", "disease_hierarchy_pooling_selected",
        "disease_scope_pooling_selected"))


def compatible(row, eligible):
    return (eligible(row) and not any(row.get(k) is True for k in (
        "disease_hierarchy_parent_context_excluded", "disease_hierarchy_source_context_excluded",
        "requires_key_review", "display_only")) and not row.get("monthly_projection_hold")
        and all(row.get(k) is not False for k in (
            "policy_poolable", "manual_poolable", "manual_pooling_eligible", "Primary Estimate",
            "scientific_pooling_eligible", "disease_scope_pooling_selected"))
        and not (row.get("subexposure_inherited") and row.get("pool_in_parent_meta_analysis") is False)
        and not (row.get("disease_hierarchy_inherited") and
                 row.get("pool_in_disease_parent_meta_analysis") is False))


def context(row):
    fields = str(row.get("context_id") or "").split("|")
    exposure = (row.get("Direct Exposure") or row.get("direct_exposure") or row.get("subexposure_source")
                or (fields[1] if len(fields) >= 3 else ""))
    endpoint = (row.get("disease_hierarchy_source_key") or row.get("Disease Evidence Source")
                or (fields[-1] if len(fields) >= 3 else row.get("Disease Endpoint")))
    return (str(row["PMID"]), key(exposure), key(endpoint), key(row.get("exposure_measurement_type")),
            str(row.get("independent_population_id") or row.get("Independent Population ID") or ""))


def choose(rows, eligible, preferred=()):
    """Change overlap flags only. Preserve all holds, other sources and unknown ties."""
    buckets = defaultdict(list)
    for row in rows:
        if row.get("PMID") and compatible(row, eligible):
            buckets[context(row)].append(row)
    changed = []
    for group in buckets.values():
        if len(group) < 2 or not any(map(selected, group)):
            continue
        # Preserve independent sex-specific rows when no combined result exists.
        strata = defaultdict(list)
        split = {sex(r) for r in group} <= {"male", "female"}
        for row in group:
            strata[sex(row) if split else "overlap"].append(row)
        for candidates in strata.values():
            if len(candidates) < 2 or not any(map(selected, candidates)):
                continue

            def rank(row):
                return (row.get("Effect ID") in preferred,
                        sex(row) in {"both", "overall"},
                        contrast(row) == "extremes",
                        selected(row),
                        any(row.get(k) is True for k in ("effect_is_adjusted", "effect_adjusted", "Effect Is Adjusted")))

            winner = max(candidates, key=rank)
            for row in candidates:
                keep = row is winner
                if selected(row) == keep:
                    continue
                reason = ("Preferred publication estimate for this outcome, population and exposure."
                          if keep else "Overlaps the selected publication estimate for this outcome and exposure.")
                row.update(subexposure_pooling_selected=keep, subexposure_pooling_reason=reason)
                if "disease_hierarchy_pooling_selected" in row:
                    row.update(disease_hierarchy_pooling_selected=keep, disease_hierarchy_pooling_reason=reason)
                changed.append(row)
    return changed
