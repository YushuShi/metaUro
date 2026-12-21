"""Resolve the uploaded field decisions against the fixed paired R3 cohort."""
import argparse
from collections import Counter, defaultdict
from copy import deepcopy
import csv
import json
import math
from pathlib import Path
import re

from review_policy import keep_question
from quantitative_completion import NON_WALD, critical_value, evidence_text

FIELDS = {"Effect measure": "effect_type", "Point estimate": "effect_size",
          "Lower confidence limit": "ci_lower", "Upper confidence limit": "ci_upper",
          "Confidence level": "ci_level", "Exposure comparison": "contrast",
          "Study population": "population", "Exposure measurement": "exposure_measurement",
          "Model adjustment": "adjustment", "Total sample size": "total_n",
          "Case count": "cases", "P value": "p_value"}
EFFECT_FIELDS = ("effect_type", "effect_size", "ci_lower", "ci_upper", "ci_level")
RATIO = {"or": "OR", "rr": "RR", "hr": "HR", "irr": "IRR", "odds ratio": "OR",
         "risk ratio": "RR", "relative risk": "RR", "hazard ratio": "HR",
         "incidence rate ratio": "IRR", "rate ratio": "IRR"}
NUM = r"(?:\d+(?:,\d{3})*(?:\.\d+)?|\.\d+)"
WALD = "two-sided normal Wald approximation"
MISSING = object()


def unpack(row):
    return row["Luna's result"].partition(" — ")[0]


def read_decisions(path, keys, human=False):
    grouped = defaultdict(list)
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        for index, row in enumerate(reader, 2):
            key = (row["PMID"], row["Exposure"], row["Disease"])
            verdict = row["Who is correct"]
            if key not in keys or (verdict == "Human review") != human:
                raise ValueError(f"Unexpected row {index} in {path.name}")
            grouped[key].append((index, unpack(row), verdict, row))
    return grouped


def primary(record):
    return next((row for row in record["estimates"] if row.get("primary")), {})


def bundle(values):
    return tuple(values.get(k) for k in EFFECT_FIELDS)


def numeric(token):
    return float(token.replace(",", ""))


def suggestion(field, text):
    """Read only the typed value introduced by each adjudication statement."""
    lead = text.split(" https://", 1)[0]
    if field == "eligibility":
        match = re.match(r"(Include|Exclude)\b", lead, re.I)
        return match[1].upper() if match else MISSING
    if field == "contrast":
        value = re.sub(r"^(?:Record exposure comparison as |Use )", "", lead, flags=re.I)
        return value.split(". ", 1)[0].rstrip(".")
    if field == "adjustment":
        return lead.removeprefix("Use model adjustment as recorded here: ").rstrip(".")
    if field == "jbi_grade":
        match = re.search(r"grade as (Good|Moderate|Fair)\b", lead, re.I)
        return match[1].title() if match else MISSING
    if field == "jbi_score":
        match = re.search(rf"score as ({NUM})%", lead, re.I)
        return numeric(match[1]) if match else MISSING
    if field == "jbi_item":
        match = re.match(r"Mark (Yes|No|Unclear|NA)\b", lead, re.I)
        return match[1].capitalize() if match else MISSING
    if field == "p_value":
        if re.match(r"Record p value as Not reported|Leave the reported .*\bP value blank", lead, re.I):
            return None
        match = re.search(rf"(?:\bwald p(?:[- ]value)?\s*|record p value as\s*)(?:≈\s*)?([<>≤≥=]?)\s*({NUM})", lead, re.I)
        if match:
            return match[1] + match[2] if match[1] in ("<", ">", "≤", "≥") else numeric(match[2])
        return MISSING
    trial = re.search(rf"cumulative (RR) ({NUM}) \(approximate (\d+)% CI ({NUM})[–-]({NUM})", lead)
    if trial:
        return dict(zip(EFFECT_FIELDS, (trial[1], numeric(trial[2]), numeric(trial[4]),
                                       numeric(trial[5]), int(trial[3])))).get(field, MISSING)
    ratio = re.match(rf"(?:Use |As coded, )(HR|OR|RR|IRR)\s*(?:≈\s*)?({NUM})", lead, re.I)
    if field == "effect_type":
        match = re.match(r"Record effect measure as (HR|OR|RR|IRR)\b", lead, re.I)
        return match[1].upper() if match else MISSING
    if field == "effect_size" and ratio:
        return numeric(ratio[2])
    patterns = {
        "effect_size": rf"^(?:Use |Record point estimate as )({NUM})",
        "ci_lower": rf"^(?:Use |Record lower confidence limit as )({NUM})",
        "ci_upper": rf"^(?:Use |Record upper confidence limit as )({NUM})",
        "ci_level": rf"^Record confidence level as ({NUM})%",
        "total_n": rf"^(?:Record N\s*=\s*|Use )({NUM})",
        "cases": rf"^(?:Record (?:cases\s*=\s*)?|Use )({NUM})",
    }
    match = re.match(patterns[field], lead, re.I) if field in patterns else None
    if not match:
        return MISSING
    return int(numeric(match[1])) if field in ("total_n", "cases") else numeric(match[1])


def same_effect(left, right):
    """Match only an equal ratio, CI and level before combining model fields."""
    keys = ("effect_type", "effect_size", "ci_lower", "ci_upper")
    return all(left.get(k) is not None and left.get(k) == right.get(k) for k in keys) and (
        left.get("ci_level") is None or right.get("ci_level") is None or left["ci_level"] == right["ci_level"])


def compatible_ratio(estimate):
    effect_type = RATIO.get(str(estimate.get("effect_type") or "").strip().lower())
    lo, hi, lev = (estimate.get(k) for k in ("ci_lower", "ci_upper", "ci_level"))
    if not (effect_type and lo and hi and lev and 0 < lo < hi and 0 < lev < 100):
        return None
    ci_text = evidence_text(estimate.get("evidence") or {}, "ci_lower", "ci_upper", "ci_level")
    if NON_WALD.search(ci_text):
        return None
    center = (math.log(lo) + math.log(hi)) / 2
    point = estimate.get("effect_size")
    if point is not None and not lo <= point <= hi:
        return None
    if point is None:
        if estimate.get("hold_primary") or not re.search(r"\bwald\b", ci_text, re.I):
            return None
        point = math.exp(center)
        estimate.update(effect_size=point, point_method="geometric midpoint of a log-Wald confidence interval")
    half = (math.log(hi) - math.log(lo)) / 2
    tolerance = max(.15 * half, min(.01, .25 * half))
    if abs(math.log(point) - center) > tolerance:
        return None
    return half / critical_value(lev)


def resolve_jbi(assessment, lanes, adjudicated, applied, audit):
    jbi = deepcopy(assessment.get("jbi") or {})
    for line, label, verdict, row in adjudicated:
        if label not in {"JBI grade", "JBI score", "Round 3 JBI grade"} and not re.search(r"JBI item \d+$", label):
            continue
        lane = verdict.lower()
        if label == "Round 3 JBI grade" and verdict not in {"Luna", "Haiku"}:
            continue
        if verdict not in {"Luna", "Haiku", "Neither", "Both"}:
            continue
        attr = {"JBI grade":"grade", "Round 3 JBI grade":"grade", "JBI score":"score_percent"}.get(label)
        donor = lanes.get(lane, {}).get("jbi") or {}
        if attr:
            value = suggestion("jbi_grade" if attr == "grade" else "jbi_score", row["Suggested fix"])
            if value is MISSING:
                value = donor.get(attr, MISSING)
            if value is not MISSING and jbi:
                jbi[attr] = value
                applied[label] = line
        elif jbi:
            index = int(label.rsplit(" ", 1)[1]) - 1
            if not 0 <= index < len(jbi.get("items") or []):
                audit[label] = "Different JBI checklist"
                continue
            value = suggestion("jbi_item", row["Suggested fix"])
            if value is MISSING and donor.get("design") == jbi.get("design"):
                value = donor["items"][index]["answer"]
            if value is not MISSING:
                jbi["items"][index].update(answer=value, basis=f"Adjudication CSV row {line}")
                applied[label] = line
    if "JBI score" not in applied and any("JBI item" in label for label in applied):
        items = jbi["items"]
        jbi["score_percent"] = round(100*sum(item["answer"] == "Yes" for item in items)/len(items), 1)
    if "JBI grade" not in applied and "Round 3 JBI grade" not in applied and jbi.get("score_percent") is not None:
        score = jbi["score_percent"]
        jbi["grade"] = "Good" if score > 80 else "Moderate" if score >= 51 else "Fair"
    return jbi or None


def approved_secondary(entry, assessment, lane):
    parts = entry[f"{lane.title()}'s result"].split(" — ")
    if len(parts) < 3:
        return None
    ratio = re.match(rf"(\S+)\s+({NUM})\s+\(CI\s+({NUM})[–-]({NUM})\)", parts[-1])
    if not ratio:
        return None
    matches = [e for e in assessment["estimates"] if not e["primary"]
               and (e.get("effect_type"), e.get("effect_size"), e.get("ci_lower"), e.get("ci_upper"))
               == (ratio[1], *(numeric(ratio[i]) for i in (2, 3, 4)))
               and (parts[1].startswith(e.get("contrast") or "\0") or e.get("contrast", "").startswith(parts[1]))]
    return matches[0] if len(matches) == 1 else None


def reconcile(record, decisions, human):
    lanes = {lane: record[lane] for lane in ("luna", "haiku")}
    raw = {lane: primary(a) for lane, a in lanes.items()}
    by_label = {label: (line, verdict, row) for line, label, verdict, row in decisions}
    context_lane = "luna"
    eligibility = lanes[context_lane]["decision"]
    applied, audit = {}, {}
    if "Eligibility" in by_label:
        line, verdict, row = by_label["Eligibility"]
        if verdict == "Haiku":
            context_lane = "haiku"
        eligibility = lanes[context_lane]["decision"]
        if verdict == "Neither":
            eligibility = suggestion("eligibility", row["Suggested fix"])
            if eligibility is MISSING:
                raise ValueError(f"Missing eligibility decision at line {line}")
        applied["Eligibility"] = line
    result = {k: v for k, v in record.items() if k not in lanes}
    rationale = lanes[context_lane]["reason"]
    if "Eligibility" in applied:
        rationale = by_label["Eligibility"][2]["Suggested fix"]
    for label in ("Screening rationale", "Exclusion code"):
        if label in by_label and by_label[label][1] in ("Luna", "Haiku"):
            line, verdict, row = by_label[label]
            if lanes[verdict.lower()]["decision"] == eligibility:
                applied[label] = line
                if label == "Screening rationale":
                    rationale = lanes[verdict.lower()]["reason"]
    pending = [number for number, label, _, _ in human
               if keep_question(label, lanes["luna"], lanes["haiku"])]
    result.update(decision=eligibility, reason=rationale, decision_source=context_lane,
                  human_review_rows=pending,
                  applied_csv_rows=applied,
                  issues=audit, estimates=[], jbi=None)
    if eligibility != "INCLUDE":
        result["exclusion_code"] = lanes[context_lane].get("exclusion_code")
        if "Exclusion code" in applied:
            result["exclusion_code"] = lanes[by_label["Exclusion code"][1].lower()].get("exclusion_code")
        return result
    assessment = lanes[context_lane]
    estimate_lane = context_lane
    point_decision = by_label.get("Point estimate")
    if point_decision and point_decision[1] in ("Luna", "Haiku"):
        point_lane = point_decision[1].lower()
        if raw[point_lane].get("effect_size") is not None and "blank for now" not in point_decision[2]["Suggested fix"].lower():
            estimate_lane = point_lane
    elif not point_decision and "Lower confidence limit" in by_label and "Upper confidence limit" in by_label:
        lo, hi = by_label["Lower confidence limit"][1], by_label["Upper confidence limit"][1]
        if lo == hi and lo in ("Luna", "Haiku") and not raw[estimate_lane].get("ci_lower"):
            estimate_lane = lo.lower()
    estimate = deepcopy(raw[estimate_lane])
    estimate.setdefault("evidence", {})
    estimate.update(primary=True, reviewer=estimate_lane)
    baseline = dict(estimate)
    custom = {}
    original_method = estimate.get("quantitative_completion", {})
    for line, label, verdict, row in decisions:
        field = FIELDS.get(label)
        if not field or verdict in ("Not applicable", "Agreement only"):
            continue
        note = row["Suggested fix"]
        donor_lane = verdict.split()[0].lower()
        if field == "p_value" and re.match(r"Leave the reported .*\bP value blank", note, re.I):
            custom[field] = (line, None)
            continue
        if field == "contrast" and "leave the primary estimate blank for now" in note.lower() and donor_lane in raw and not same_effect(baseline, raw[donor_lane]):
            custom[field] = (line, suggestion(field, note))
            estimate["hold_primary"] = True
            continue
        if field == "p_value" and (verdict == "Derived" or "derived wald p" in note.lower() or "two-sided wald p" in note.lower()):
            custom[field] = (line, suggestion(field, note))
            continue
        if verdict in ("Neither", "Derived"):
            value = suggestion(field, note)
            if value is MISSING:
                audit[label] = f"CSV row {line} requires a typed value"
                continue
            custom[field] = (line, value)
            if field == "effect_size":
                declared = re.match(rf"Use (HR|OR|RR|IRR)\s+{NUM}", note, re.I)
                if declared:
                    custom.setdefault("effect_type", (line, declared[1].upper()))
            if field == "contrast" and "leave the primary estimate blank" in note.lower():
                estimate["hold_primary"] = True
            continue
        if donor_lane in raw:
            donor = raw[donor_lane]
            value = donor.get(field)
            if donor_lane != estimate_lane and field in EFFECT_FIELDS and value != estimate.get(field):
                if not same_effect(baseline, donor) and field != "ci_level":
                    audit[label] = f"CSV row {line} is for a different model estimate"
                    continue
            if field == "p_value" and donor_lane != estimate_lane and not same_effect(baseline, donor):
                audit[label] = f"CSV row {line} does not identify a p-value for the selected estimate"
                continue
            if field == "contrast" and donor_lane != estimate_lane and not same_effect(baseline, donor):
                audit[label] = f"CSV row {line} describes a different model estimate"
                continue
            estimate[field] = value
            evidence = donor.get("evidence", {}).get(field)
            if evidence:
                estimate["evidence"][field] = evidence
            else:
                estimate["evidence"].pop(field, None)
            if field == "p_value" and donor.get("quantitative_completion", {}).get("p_from_ci"):
                estimate["p_value_method"] = WALD
            applied[label] = line
    if "effect_size" in custom and not {"ci_lower", "ci_upper"} <= custom.keys():
        if custom["effect_size"][1] != baseline.get("effect_size") and record["pmid"] != "34670909":
            for field in ("ci_lower", "ci_upper", "p_value"):
                estimate[field] = None
                estimate["evidence"].pop(field, None)
    for field, (line, value) in custom.items():
        if value is MISSING:
            audit[field] = f"CSV row {line} gives no usable value"
            continue
        estimate[field] = value
        estimate["evidence"][field] = {"component": "adjudicated_fields.csv", "location": f"row {line}"}
        applied[field] = line
    if estimate.get("hold_primary"):
        for field in ("effect_size", "ci_lower", "ci_upper", "p_value"):
            estimate[field] = None
            estimate["evidence"].pop(field, None)
    if bundle(estimate) != bundle(baseline) and "p_value" not in custom:
        reversed_contrast = (estimate.get("effect_size") and baseline.get("effect_size")
                             and math.isclose(estimate["effect_size"] * baseline["effect_size"], 1, rel_tol=.006))
        if not reversed_contrast:
            estimate["p_value"] = None
            estimate["evidence"].pop("p_value", None)
    if "p_value" in custom and custom["p_value"][1] is not None:
        line = custom["p_value"][0]
        if any(d[0] == line and (d[2] == "Derived" or "wald p" in d[3]["Suggested fix"].lower()) for d in decisions):
            estimate["p_value_method"] = WALD
    if original_method.get("p_from_ci") and "p_value" not in custom and estimate.get("p_value") == baseline.get("p_value"):
        estimate["p_value_method"] = WALD
    if any("confirm eligibility before using the estimate" in d[3]["Suggested fix"].lower()
           or "keep the intake reference check open before pooling" in d[3]["Suggested fix"].lower() for d in decisions):
        estimate["hold_primary"] = True
    estimate.pop("quantitative_completion", None)
    if bundle(estimate) == bundle(baseline) and original_method:
        estimate["quantitative_completion"] = original_method
    estimate["standard_error"] = compatible_ratio(estimate)
    if estimate.get("p_value") is None and estimate["standard_error"] and estimate.get("effect_size") != 1:
        p = math.erfc(abs(math.log(estimate["effect_size"]))/estimate["standard_error"]/math.sqrt(2))
        if p > 0:
            estimate.update(p_value=p, p_value_method=WALD)
    result["jbi"] = resolve_jbi(assessment, lanes, decisions, applied, audit)
    result["estimates"].append(estimate)
    for source_estimate in assessment["estimates"]:
        if not source_estimate.get("primary"):
            result["estimates"].append({**source_estimate, "reviewer": context_lane})
    for line, label, verdict, row in decisions:
        if not verdict.endswith("(this entry)"):
            continue
        lane = verdict.split()[0].lower()
        extra = approved_secondary(row, lanes[lane], lane)
        if extra:
            if not any(other.get("reviewer") == lane and bundle(other) == bundle(extra)
                       and other.get("contrast") == extra.get("contrast")
                       and other.get("population") == extra.get("population") for other in result["estimates"]):
                result["estimates"].append({**extra, "reviewer": lane})
            applied[label] = line
        else:
            audit[label] = f"CSV row {line} could not be identified uniquely"
    result["poolable"] = bool(estimate["standard_error"] and not estimate.get("hold_primary")
                              and (result.get("jbi") or {}).get("grade") in ("Moderate", "Good"))
    return result


def build(extractions, adjudications, human_queue, output, status=None):
    records = [json.loads(line) for line in extractions.read_text().splitlines()]
    key = lambda r: (r["pmid"], r["exposure"], r["cancer"])
    keys = {key(r) for r in records}
    adjudicated = read_decisions(adjudications, keys)
    human = read_decisions(human_queue, keys, human=True)
    if len(keys) != len(records) or set(adjudicated) != keys:
        raise ValueError("Adjudication inputs do not cover the paired R3 cohort")
    results = [reconcile(record, adjudicated[key(record)], human[key(record)]) for record in records]
    with output.open("w", encoding="utf-8") as stream:
        for record in results:
            stream.write(json.dumps(record, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n")
    if status is not None:
        with status.open("w", encoding="utf-8-sig", newline="") as stream:
            fields = ["pmid", "context_id", "source_manifest_sha256", "human_review_pending"]
            writer = csv.DictWriter(stream, fieldnames=fields, lineterminator="\n")
            writer.writeheader()
            for record in results:
                writer.writerow({**{k: record[k] for k in fields[:-1]},
                                 "human_review_pending": str(bool(record["human_review_rows"])).lower()})
    print(dict(Counter(r["decision"] for r in results)),
          "poolable", sum(r.get("poolable", False) for r in results),
          "poolable without N", sum(r.get("poolable", False) and r["estimates"][0].get("total_n") is None for r in results),
          "unresolved application issues", sum(len(r["issues"]) for r in results))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("extractions", "adjudications", "human_queue", "output"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--status", type=Path, help="Export source-bound comparison status for cleanup")
    build(**vars(parser.parse_args()))
