"""One estimate per study population, with explicit sex-specific alternatives."""
from collections import defaultdict
from copy import deepcopy
import hashlib
import math
import re

from automation.estimate_preference import compatible, context, contrast, selected, sex


def identify(row, source, label):
    """Keep the original cohort lookup but distinguish each effect in the UI."""
    lineage = source["Effect ID"]
    row["cohort_source_effect_id"] = source.get("cohort_source_effect_id") or lineage
    row["Record ID"] = row["Effect ID"] = lineage + ":" + label
    for name in ("disease_hierarchy_projection_id", "subexposure_projection_id"):
        if source.get(name):
            row[name] = hashlib.sha256((source[name] + ":" + label).encode()).hexdigest()


def baselines(catalog, settings, disease, resolve):
    risks = {s: resolve(catalog, disease, None, dict(settings, sex=s))["p0"]
             for s in ("male", "female")}
    if any(p is None or p <= 0 for p in risks.values()):
        # The subtype has no matched SEER series. No parent-site substitution.
        return dict(male=None, female=None)
    return risks


def standardize(pair, risks, convert):
    """Ratio of 1:1 standardized risks. Delta-method CI for independent strata.

    Log SEs use the converted 95% limits. Conditional on the baseline risks,
    the derivative of log(RR) wrt log(RR_s) is p_s*RR_s / sum(p_i*RR_i).
    For unavailable baselines use the native rare-disease approximation and
    average the two ratios, as pre-specified for unsupported cancer subtypes.
    """
    terms, deviations, weights = [], [], {}
    available = all(risks.get(s) for s in ("male", "female"))
    for s in ("male", "female"):
        r = pair[s]
        p = risks[s] if available else None
        rr, low, high = [convert(r[k], r["Effect Type"], p)
                         for k in ("Effect Size", "Lower CI", "Upper CI")]
        if not (0 < low <= rr <= high and low < high and math.isfinite(high)):
            raise ValueError("Invalid sex-specific ratio or 95% limits")
        weights[s] = p / sum(risks.values()) if available else .5
        term = weights[s] * rr
        terms.append(term)
        deviations.append(term * math.log(high / low) / 3.92)
    rr = sum(terms)
    se = math.hypot(*deviations) / rr
    result = {"Effect Type": "RR", "Effect Size": rr, "Lower CI": rr * math.exp(-1.96 * se),
              "Upper CI": rr * math.exp(1.96 * se)}
    result.update({"Original " + k: v for k, v in result.items()})
    result.update({"SE": se, "P Value": math.erfc(abs(math.log(rr) / se) / math.sqrt(2)),
                   "sex_standardization": {"sex_proportions": [.5, .5], "risks": risks,
                                           "rr_weights": weights, "method": "ratio_of_risks" if available
                                           else "equal_rr_weights", "ci": "independent_log_delta"}})
    return result


def paired_row(male, female, risks, convert):
    fields = ("Effect ID", "Effect Type", "Effect Size", "Lower CI", "Upper CI", "Sample Size",
              "Cases", "comparison_type", "Quality Score")
    pair = {s: {k: r.get(k) for k in fields} for s, r in [("male", male), ("female", female)]}
    row = deepcopy(male)
    identify(row, male, "both")
    for k in ("extraction_evidence", "extraction_supporting_text", "combined_source_extraction",
              "r3_effect_p_value", "combined_p_value_resolution", "independent_population_id",
              "Independent Population ID", "comparison_group", "reference_group", "adjusted_model",
              "combined_source_estimate_index", "Estimated Cases", "estimated_cases", "reported_effect_type"):
        row.pop(k, None)
    row.update(standardize(pair, risks, convert))
    row.update(sex_pair=pair, combined_source="sex_standardization", effect_inverted=False,
               subexposure_pooling_selected=True, comparison_direction="higher_vs_lower",
               subexposure_pooling_reason="One estimate standardized to equal numbers of men and women.")
    if "disease_hierarchy_pooling_selected" in row:
        row["disease_hierarchy_pooling_selected"] = True
    row["Gender"] = "Men and women"
    row["Population"] = "Men and women standardized in a 1:1 ratio"
    row["Study"] = str(male.get("Study") or male["PMID"]).split("]")[0].split(" — ")[0].strip()
    if "[" in row["Study"]:
        row["Study"] += "]"
    row["Study"] += " — standardized, both sexes"
    row["comparison_type"] = " | ".join(s.title() + ": " + str(pair[s]["comparison_type"] or "as reported")
                                          for s in pair)
    if female.get("Quality Score") == "Moderate":
        row["Quality Score"] = "Moderate"
        for name in ("Quality %", "JBI"):
            row[name] = female.get(name)
    for name in ("Sample Size", "Cases"):
        a, b = male.get(name), female.get(name)
        # Hu et al. report study totals on each row.
        if str(row["PMID"]) == "18420355" and a == b:
            row[name] = a
        elif a is None or b is None:
            row[name] = None
        else:
            row[name] = int(float(str(a).replace(",", ""))) + int(float(str(b).replace(",", "")))
    if row["Sample Size"] is None:
        row["r3_wald_poolable"] = True
    return row


def assign_views(rows, eligible, risks, convert):
    """Append a standardized effect only if both eligible strata lack a joint row."""
    groups = defaultdict(list)
    for r in rows:
        if r.get("PMID") and compatible(r, eligible):
            *group, population = context(r)
            population = re.sub(r" (?:female|male|men|women)$", "", " ".join(population.lower().split(":")))
            groups[(*group, population)].append(r)
    for group in groups.values():
        if len(group) < 2 or not any(map(selected, group)):
            continue
        def best(candidates):
            return max(candidates, key=lambda r: (r.get("sex_review_priority") is True,
                       contrast(r) == "extremes", selected(r), r.get("effect_is_adjusted") is True), default=None)
        options = {s: best([r for r in group if sex(r) == s]) for s in ("male", "female")}
        joint = best([r for r in group if sex(r) in {"both", "overall"} and selected(r)])
        unknown = best([r for r in group if sex(r) == "unspecified" and selected(r)])
        if joint is None and all(options.values()):
            joint = paired_row(options["male"], options["female"], risks, convert)
            rows.append(joint)
            group.append(joint)
        elif not joint and not unknown:
            continue
        views = {"both": joint or unknown, **{s: r or joint or unknown for s, r in options.items()}}
        for r in group:
            r["estimate_sex_views"] = [k for k, v in views.items() if v is r]
            r["subexposure_pooling_selected"] = views["both"] is r
            if "disease_hierarchy_pooling_selected" in r:
                r["disease_hierarchy_pooling_selected"] = views["both"] is r
            if not selected(r):
                r["subexposure_pooling_reason"] = "Not selected for the current sex setting."


def request_frame(frame, active, resolve, convert):
    """Apply the requested view to saved rows before case and cohort filters."""
    if frame.empty:
        return frame
    requested = active["settings"]["sex"]
    risks = None
    for i, record in frame.iterrows():
        views = record.get("estimate_sex_views")
        if isinstance(views, list):
            use = requested in views
            reason = "Selected for the current sex setting." if use else "Not selected for the current sex setting."
            frame.at[i, "subexposure_pooling_selected"] = use
            frame.at[i, "subexposure_pooling_reason"] = reason
            if "disease_hierarchy_pooling_selected" in frame:
                frame.at[i, "disease_hierarchy_pooling_selected"] = use
                frame.at[i, "disease_hierarchy_pooling_reason"] = reason
        elif (requested, sex(record)) in {("male", "female"), ("female", "male")}:
            frame.at[i, "subexposure_pooling_selected"] = False
            frame.at[i, "subexposure_pooling_reason"] = "Not eligible for the requested sex."
        if requested == "both" and isinstance(record.get("sex_pair"), dict):
            if risks is None:
                risks = baselines(active["sex_catalog"], active["settings"], active["disease"], resolve)
            for name, value in standardize(record["sex_pair"], risks, convert).items():
                frame.at[i, name] = value
    return frame
