"""Summarize the paired assessments and all billed attempts, including incomplete work."""
from collections import Counter, defaultdict
import csv
from decimal import Decimal
from datetime import datetime, timezone
import json
from pathlib import Path
import re

from quantitative_completion import complete_assessment
from r3_protocol import FIELDS

COMPARISON_FIELDS = (*FIELDS, "cases", "ci_level", "p_value")
from review import RUN, load, retrieval_checks, retrieval_skip_reason, store


def write_csv(name, fields, rows):
    temporary = RUN/(name+".part")
    with temporary.open("w",newline="",encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f,fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    temporary.replace(RUN/name)


def primary(row):
    return next((e for e in row.get("estimates",[]) if e.get("primary") is True), {})


def text(value):
    return re.sub(r"\s+"," ",str(value or "").strip()).casefold()


def field_value(field, value):
    if value is None:
        return None
    if field=="p_value":
        token=str(value).strip().casefold().replace("≤","<=").replace("≥",">=")
        match=re.fullmatch(r"(?:p(?:[ -]?value)?\s*)?(<=|>=|<|>|=)?\s*((?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)",token)
        if match:
            return (match.group(1) or "=",Decimal(match.group(2)))
    if field=="effect_type":
        synonyms={"odds ratio":"or","risk ratio":"rr","relative risk":"rr","hazard ratio":"hr","incidence rate ratio":"irr"}
        return synonyms.get(text(value),text(value))
    return text(value) if isinstance(value,str) else value


def category(a, b, field):
    if a is None and b is None:
        return "both missing"
    if a is None or b is None:
        return "Haiku only" if a is None else "Luna only"
    return "agree" if field_value(field,a)==field_value(field,b) else "different"


def effect_tuple(estimate):
    fields = ("effect_type", "effect_size", "ci_lower", "ci_upper", "ci_level")
    values = tuple(field_value(k,estimate.get(k)) for k in fields)
    return values if all(x is not None for x in values) else None


def compare_selections(a, b, left, right):
    luna = effect_tuple(left)
    haiku = effect_tuple(right)
    if luna is None or haiku is None:
        return "One or both primary estimates lack a complete confidence interval or measure"
    if luna == haiku:
        return "Same primary measure, point and confidence interval"
    luna_in_haiku = any(effect_tuple(e) == luna for e in b["estimates"] if e.get("primary") is False)
    haiku_in_luna = any(effect_tuple(e) == haiku for e in a["estimates"] if e.get("primary") is False)
    if luna_in_haiku and haiku_in_luna:
        return "Both primary estimates also appear among the other reviewer's secondary estimates"
    if luna_in_haiku:
        return "Luna's primary estimate appears among Haiku's secondary estimates"
    if haiku_in_luna:
        return "Haiku's primary estimate appears among Luna's secondary estimates"
    return "Distinct primary estimates without an exact secondary match"


def r2_reasons(article):
    tracks = [track for context in article["contexts"] for track in context["r2_baseline_by_track"].values()
              if track and track.get("eligibility") == "INCLUDE"]
    missing = any(track.get("missing_key_fields") or track.get("invalid_key_fields") for track in tracks)
    fair = any((track.get("jbi") or {}).get("grade") == "Fair" for track in tracks)
    if missing and fair:
        return "Missing or invalid quantitative fields and Fair JBI"
    if missing:
        return "Missing or invalid quantitative fields only"
    if fair:
        return "Fair JBI only"
    return "Other recorded R3 criterion"


def all_receipts():
    totals = defaultdict(lambda: {"calls":0,"reported_cost_usd":Decimal(0),"unreported_cost_calls":0,
                                  "input_tokens":0, "output_tokens":0,"input_cost_usd":Decimal(0),"output_cost_usd":Decimal(0),
                                  "missing_input_cost_calls":0,"missing_output_cost_calls":0,"pending_calls":0,"finished_without_reported_total":0})
    for path in sorted((RUN/"receipts").glob("*.json")):
        rec = load(path)
        if not rec.get("request_key") or not rec.get("model_requested"):
            continue
        model = rec.get("model_requested") or rec.get("reviewer") or "unknown"
        rollup = totals[model]
        rollup["calls"] += 1
        cost = rec.get("gateway_cost_usd") or {}
        if rec.get("status") == "prepared":
            rollup["pending_calls"] += 1
        elif cost.get("total") is None:
            rollup["finished_without_reported_total"] += 1
        for k, label, unknown in (("total","reported_cost_usd","unreported_cost_calls"),
                                  ("input","input_cost_usd","missing_input_cost_calls"),
                                  ("output","output_cost_usd","missing_output_cost_calls")):
            if cost.get(k) is None:
                rollup[unknown] += 1
            else:
                rollup[label] += Decimal(str(cost[k]))
        for k in ("input_tokens","output_tokens"):
            rollup[k] += (rec.get("usage") or {}).get(k) or 0
    return {m:{k:(str(v) if isinstance(v,Decimal) else v) for k,v in x.items()} for m,x in totals.items()}

def coverage(rows):
    baseline=load(RUN/"baseline_r3_coverage.json")
    survivors=set(baseline["r2_survivors"])
    native=set(baseline["native_review_pmids"])
    preprint=set(baseline["linked_preprint_review_pmids"])
    new={r["pmid"] for r in rows if r["paired_review_status"]=="paired"}
    if not new <= survivors:
        raise ValueError("A reviewed article is outside the pinned R2 cohort")
    return {"r2_survivors":len(survivors),"baseline_native_journal_r3":len(native),
            "baseline_including_linked_preprint":len(native|preprint),
            "native_or_new_journal_r3":len(native|new),
            "new_journal_reviews_among_previously_native_screened":len(native&new),
            "native_or_new_r3_including_linked_preprint":len(native|new|preprint),
            "separate_baseline_astra_adjudications_beyond_native_r3":len(set(baseline["additional_adjudication_pmids"])-native)}


def compare_articles(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[row["pmid"]].append(row)
    ranks = {"Fair": 0, "Moderate": 1, "Good": 2}
    changes = {lane: Counter() for lane in ("luna", "haiku")}
    fair = {lane: Counter() for lane in changes}
    jointly_included = jbi_disagreements = 0
    differing_values = Counter()
    one_sided_values = Counter()
    for contexts in groups.values():
        included = [r for r in contexts if r["luna_decision"] == r["haiku_decision"] == "INCLUDE"]
        if included:
            jointly_included += 1
            jbi_disagreements += any(r["luna_r3_jbi"] != r["haiku_r3_jbi"] for r in included)
            for field in COMPARISON_FIELDS:
                outcomes = {r[field + "_comparison"] for r in included}
                differing_values[field] += "different" in outcomes
                one_sided_values[field] += bool(outcomes & {"Luna only", "Haiku only"})
        for lane in changes:
            pairs = [(r[lane + "_r2_jbi"], r[lane + "_r3_jbi"]) for r in contexts
                     if r[lane + "_r2_jbi"] in ranks and r[lane + "_r3_jbi"] in ranks]
            if not pairs:
                continue
            directions = {ranks[new] - ranks[old] for old, new in pairs}
            higher, lower = max(directions) > 0, min(directions) < 0
            label = "both higher and lower" if higher and lower else "higher" if higher else "lower" if lower else "all unchanged"
            changes[lane][label] += 1
            fair_reviews = [new for old, new in pairs if old == "Fair"]
            if fair_reviews:
                fair[lane]["comparable_articles_with_fair_at_r2"] += 1
                fair[lane]["at_least_one_fair_grade_improved"] += any(new != "Fair" for new in fair_reviews)
    return {"articles_with_at_least_one_jointly_included_context": jointly_included,
            "articles_with_at_least_one_interreviewer_jbi_disagreement": jbi_disagreements,
            "articles_with_different_numbers_or_measures": differing_values,
            "articles_with_fields_available_for_only_one_reviewer": one_sided_values,
            "jbi_change_from_r2": changes, "fair_jbi_change_from_r2": fair}


def write_comparison_summary(summary):
    pretty={"effect_type":"Effect measure","effect_size":"Point estimate","ci_lower":"Lower confidence limit",
            "ci_upper":"Upper confidence limit","total_n":"Analytic sample size","cases":"Cases",
            "ci_level":"Confidence level","p_value":"P value"}
    counts = summary["primary_estimate_fields"]
    cost=Decimal(summary["gateway_reported_usd"])
    lines = ["metaUro independent R3 reviews",
             f'Updated {datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")}',
             "",
             f'{summary["paired_articles"]} of {summary["cohort_articles"]} articles have complete Luna and Haiku reviews. '
             f'These cover {summary["paired_contexts"]} exposure–cancer combinations.',
             f'The review process deleted the source files from the article folders for {summary["articles_cleaned"]} paired articles.',
             f'{summary["paired_supplements"]["articles_with_supplement_files"]} paired articles supplied '
             f'{summary["paired_supplements"]["distinct_files_within_articles"]} supplemental files. '
             'Each file was included in both reviewers’ inputs.',
             "Calculated fields use two-sided normal Wald approximations. The comparison table labels derived values.",
             "",
             "Primary estimates where both reviewers included the exposure–cancer combination",
             "Field                         Equal  Different  Luna only  Haiku only  Both missing"]
    for field,c in counts.items():
        lines.append(f'{pretty[field]:<29}{c.get("agree",0):>6}{c.get("different",0):>11}{c.get("Luna only",0):>11}{c.get("Haiku only",0):>12}{c.get("both missing",0):>14}')
    article_stats = summary["article_comparison"]
    lines.extend(["", "Differences counted once per article for each field",
                  f'{article_stats["articles_with_at_least_one_jointly_included_context"]} articles have at least one exposure–cancer combination included by both reviewers.',
                  "Field                        Different values   One lane only"])
    for field in counts:
        changed = article_stats["articles_with_different_numbers_or_measures"].get(field, 0)
        one_sided = article_stats["articles_with_fields_available_for_only_one_reviewer"].get(field, 0)
        lines.append(f'{pretty[field]:<31}{changed:>14}{one_sided:>20}')
    lines.extend(["An article can appear in both columns if its comparisons differ across exposures.",
                  "","Previously missing or invalid R2 fields recovered in the primary R3 estimate",
                  "Each fraction counts field values in comparisons retained on the same track at R2 and R3.",
                  "Field                         Luna / Sol R2      Haiku / Claude R2"])
    for field in counts:
        cells=[]
        for lane in ("luna","haiku"):
            gap=summary["quantitative_recovery_from_r2"][lane].get(field,{})
            cells.append(f'{gap.get("recovered",0)}/{gap.get("flagged_at_r2",0)}' if gap else "—")
        lines.append(f'{pretty[field]:<29}{cells[0]:>13}{cells[1]:>22}')
    cov=summary["r2_survivor_coverage"]
    lines.extend(["","R3 coverage among all R2 survivors, counted once per PMID",
                  f'  {cov["r2_survivors"]} articles passed R2 on at least one track.',
                  f'  {cov["baseline_native_journal_r3"]} had a journal-based R3 screening record in the November 27 release. '
                  f'Including the separately reviewed linked preprint gives {cov["baseline_including_linked_preprint"]}.',
                  f'  {cov["native_or_new_journal_r3"]} have a published R3 screening record or a completed journal-based pair from this local run.',
                  f'  The release also has separate full-text adjudications for {cov["separate_baseline_astra_adjudications_beyond_native_r3"]} additional articles outside its R3 screening tables.',
                  "","R2 reasons for the fixed 465 articles, counted once per article across included R2 assessments"])
    for key,n in summary["cohort_r2_reasons"].items():
        lines.append(f"  {key}   {n}")
    if any(stage.startswith("Skipped:") for stage in summary["article_stages"]):
        lines.extend(["", "Articles without a completed pair, by retrieval or screening status"])
        for stage, count in summary["article_stages"].items():
            if stage != "Both reviews complete":
                lines.append(f"  {stage}   {count}")
    lines.extend(["","Counts in the comparison table use the values the reviewers selected. The CSV gives each reviewer's exposure contrast, "
                  "population, adjustment model and source location so readers can distinguish a different interpretation "
                  "from a transcription discrepancy.","","Comparison with secondary estimates"])
    for key,n in summary["primary_secondary_matching"].items():
        lines.append(f"  {key}   {n}")
    lines.extend(["","Matches require the same effect measure, point estimate, confidence limits and confidence level. "
                  "Population and contrast are available alongside these figures.","","R3 eligibility decisions by exposure–cancer combination"])
    for key,n in summary["decision_pairs"].items():
        lines.append(f"  {key}   {n}")
    agreement=summary["r3_jbi_agreement"]
    lines.extend(["","JBI grades for the exposure–cancer combinations both reviewers included",
                  f'  Same grade   {agreement["same_grade"]}',
                  f'  Higher grade from Luna   {agreement["luna_higher"]}',
                  f'  Higher grade from Haiku   {agreement["haiku_higher"]}',
                  "","Changes in JBI category by exposure–cancer combination"])
    for lane,transitions in summary["jbi_change_from_r2"].items():
        lines.append("  "+{"luna_vs_sol":"Luna R3 compared with Sol R2","haiku_vs_claude":"Haiku R3 compared with Claude R2"}[lane])
        for key,n in transitions.items():
            lines.append(f"    {key}   {n}")
    lines.extend(["", "JBI changes counted once per article on each track",
                  f'  Luna and Haiku assigned different grades in at least one jointly included comparison for {article_stats["articles_with_at_least_one_interreviewer_jbi_disagreement"]} articles.'])
    for lane, transitions in article_stats["jbi_change_from_r2"].items():
        prior = "Sol" if lane == "luna" else "Claude"
        n = sum(transitions.values())
        fair = article_stats["fair_jbi_change_from_r2"][lane]
        lines.append(f'  {lane.title()} versus {prior} R2, {n} articles with comparable JBI grades. '
                     f'{transitions.get("higher",0)} higher, {transitions.get("lower",0)} lower, '
                     f'{transitions.get("both higher and lower",0)} changed in both directions, {transitions.get("all unchanged",0)} unchanged.')
        lines.append(f'    At least one earlier Fair grade improved in {fair.get("at_least_one_fair_grade_improved",0)} of '
                     f'{fair.get("comparable_articles_with_fair_at_r2",0)} articles with a comparable Fair grade at R2.')
    lines.extend(["",f"Cornell gateway charges recorded so far   USD {cost:.6f}"])
    for model,roll in summary["cost_by_model"].items():
        charge=Decimal(roll["reported_cost_usd"])
        lines.append(f'  {model}   USD {charge:.6f} across {roll["calls"]} submitted calls, '
                     f'{roll["pending_calls"]} pending and {roll["finished_without_reported_total"]} finished without a total charge in the receipt.')
    lines.append("Gateway totals include setup and incomplete requests. The session does not expose separate Codex subagent billing.")
    counts = summary["quantitative_completion"]
    no_point_estimate = counts["p_exclusion_reasons"].get("no_effect_estimate", 0)
    lines.extend(["", "Uncertainty checks across both reviewers and all estimates",
                  f'  CIs calculated from the effect and its p-value   {counts["ci_from_p"]}',
                  f'  P-values calculated from the effect and its CI   {counts["p_from_ci"]}',
                  f'  Original p-values excluded from the effect-specific field   {counts["excluded_reported_p"]}',
                  f'    P-values associated with different tests or effect measures   {counts["excluded_reported_p"] - no_point_estimate}',
                  f'    P-values with no extracted point estimate   {no_point_estimate}',
                  "  Analytic sample size requires separate source information."])
    dest=RUN/"comparison_summary.txt"
    tmp=dest.with_suffix(".tmp")
    tmp.write_text("\n".join(lines)+"\n")
    tmp.replace(dest)


def main():
    cohort = load(RUN/"cohort.json")["records"]
    checks = retrieval_checks()
    visit_file = RUN/"publisher_browser_visits.json"
    browser = load(visit_file) if visit_file.exists() else {}
    visits = {str(v["pmid"]):v for v in browser.get("visits",[])}
    sweep_path=RUN/"browser_sweep.json"
    if sweep_path.exists():
        visits.update({str(p):dict(rec,publisher_url=rec.get("opened")) for p,rec in load(sweep_path).get("visits",{}).items()})
    extra_visits={}
    for filename in ("browser_manual_revisit.json","browser_archive_sweep.json","browser_fulltext_sweep.json","browser_pdf_sweep.json"):
        p=RUN/filename
        if p.is_file():
            for pmid,record in load(p).get("visits",{}).items():
                extra_visits[pmid]=record
    available_links=load(RUN/"browser_discovered_links.json") if (RUN/"browser_discovered_links.json").is_file() else {}
    waiting_pdfs=defaultdict(set)
    arrivals=RUN/"pdf_arrival_association_audit.json"
    for name,observation in (load(arrivals).get("observations",{}) if arrivals.is_file() else {}).items():
        candidates=observation.get("associated_pmid_candidates",[])
        if len(candidates)!=1 or not observation.get("pdf_signature") or not observation.get("page_count"):
            continue
        if observation.get("publisher_declared_supplement_source_match") or not Path(name).is_file():
            continue
        waiting_pdfs[candidates[0]].add(observation["sha256"])
    status_rows, pairs = [], []
    status_counts = Counter()
    differences = {k:Counter() for k in COMPARISON_FIELDS}
    alignment = Counter()
    primary_secondary = Counter()
    decisions = Counter()
    jbi = Counter()
    jbi_changes = {"luna_vs_sol":Counter(), "haiku_vs_claude":Counter()}
    quantitative_recovery={"luna":defaultdict(Counter),"haiku":defaultdict(Counter)}
    completion = Counter(ci_from_p=0, p_from_ci=0, excluded_reported_p=0)
    estimates_checked = 0
    completed_primary = Counter()
    p_exclusions = Counter()
    articles_with_supplements = supplemental_files = 0
    for article in cohort:
        pmid = article["pmid"]
        out = RUN/"results"/pmid
        pair = out/"paired.json"
        manifest_path = RUN/"articles"/pmid/"manifest.json"
        manifest = load(manifest_path) if manifest_path.exists() else {}
        astat = (manifest.get("article") or {}).get("status","pending retrieval")
        sstat = (manifest.get("supplements") or {}).get("status","pending retrieval")
        partial = any(out.glob("*.response.json")) if out.is_dir() else False
        status = "paired" if pair.exists() else "review incomplete" if partial else "open"
        status_counts[astat] += 1
        status_row = {"pmid":pmid,"title":article["title"],"r2_reason":r2_reasons(article),"article_status":astat,"supplement_status":sstat,
                      "paired_review_status":status,"contexts":len(article["contexts"]),"source_files_deleted":""}
        audit_path = RUN/"supplement_audit"/(pmid+".json")
        check = load(audit_path) if audit_path.exists() else {}
        reviewed_hash=check.get("primary_pdf_sha256") or check.get("primary_html_sha256")
        status_row["supplement_audit"] = check.get("status","") if reviewed_hash and reviewed_hash == manifest.get("article",{}).get("sha256") else ""
        status_row["publisher_browser_outcome"] = visits.get(pmid,{}).get("outcome","")
        status_row["publisher_url"] = visits.get(pmid,{}).get("publisher_url","")
        links=available_links.get(pmid,{})
        main_source=manifest.get("article") or {}
        identity=main_source.get("identity") or {}
        status_row["source_format"]=main_source.get("kind","")
        status_row["documented_source_edition"]=identity.get("source_edition","")
        status_row["latest_browser_followup"]=extra_visits.get(pmid,{}).get("outcome","")
        status_row["journal_pdf_link"]=next((x["url"] for x in links.get("pdf_links",[])),"")
        status_row["supplement_links_identified"]=len(links.get("supplement_links",[]))
        display_status="Full text still needed"
        if waiting_pdfs.get(pmid):
            display_status="Candidate PDF downloaded, verification pending"
        if astat in {"verified","verified_full_text"}:
            display_status="Full text obtained"
            if sstat not in {"none_declared","complete"} and not status_row["supplement_audit"].startswith("none_declared"):
                display_status="Full text obtained, supplement verification pending"
            vis=RUN/"articles"/pmid/"visual_assets.json"
            if vis.is_file() and load(vis).get("incomplete_asset_count",0):
                display_status="Full text obtained, figure or table files pending"
        if status=="review incomplete":
            display_status="At least one reviewer response saved, pair pending"
        if status=="paired":
            display_status="Both reviews complete"
        retrieval = checks.get(pmid, {})
        skip_reason = retrieval_skip_reason(retrieval)
        if skip_reason and status != "paired":
            display_status = skip_reason
            status_row["paired_review_status"] = "skipped"
        status_row["publication_language"] = ", ".join(retrieval.get("publication_languages", []))
        status_row["full_text_format_check"] = retrieval.get("full_text_format", "")
        status_row["retrieval_url"] = retrieval.get("retrieval_url", "")
        status_row["retrieval_url_type"] = retrieval.get("retrieval_url_type", "")
        status_row["current_stage"]=display_status
        status_rows.append(status_row)
        if not pair.exists():
            continue
        bundle = load(pair)
        supplementary = {item["sha256"] for item in bundle["source_files"]
                         if re.fullmatch(r"supplement-\d+", item["component"])}
        articles_with_supplements += bool(supplementary)
        supplemental_files += len(supplementary)
        status_row["source_files_deleted"] = bundle.get("downloaded_components_deleted",False)
        by_model = {"luna":{}, "haiku":{}}
        for name in bundle["results"]:
            doc = load(out/name)
            for r in doc["assessment"]["results"]:
                assessed = complete_assessment(pmid, r)
                by_model[doc["reviewer"]][r["context_id"]] = assessed
                for estimate in assessed["estimates"]:
                    estimates_checked += 1
                    changes = estimate.get("quantitative_completion", {})
                    completion.update(changes.keys())
                    if "excluded_reported_p" in changes:
                        p_exclusions[changes["excluded_reported_p"]["reason"]] += 1
                    if estimate.get("primary"):
                        completed_primary.update(changes.keys())
        for context in article["contexts"]:
            cid = context["context_id"]
            a,b = (by_model[m][cid] for m in ("luna","haiku"))
            a_est,b_est = primary(a),primary(b)
            row = {"pmid":pmid, "context_id":cid, "exposure":context["exposure"], "cancer":context["cancer"],
                   "luna_decision":a["decision"],"haiku_decision":b["decision"],"luna_reason":a["reason"],"haiku_reason":b["reason"]}
            decisions[(a["decision"], b["decision"])] += 1
            for label, prev, response, est in (("luna","Sol",a,a_est),("haiku","Claude",b,b_est)):
                changes = est.get("quantitative_completion", {})
                row[label+"_ci_from_p"] = "ci_from_p" in changes
                row[label+"_p_from_ci"] = "p_from_ci" in changes
                excluded = changes.get("excluded_reported_p", {})
                row[label+"_excluded_reported_p"] = excluded.get("value")
                row[label+"_excluded_p_reason"] = excluded.get("reason")
                prior = context["r2_baseline_by_track"].get(prev) or {}
                baseline = prior.get("jbi") or {}
                flagged=set(prior.get("missing_key_fields") or [])|set(prior.get("invalid_key_fields") or [])
                if prior.get("eligibility")=="INCLUDE" and response["decision"]=="INCLUDE":
                    comparable=[field for field in COMPARISON_FIELDS if field in flagged]
                    row[label+"_r2_flagged_fields"]=" | ".join(comparable)
                    recovered=[field for field in comparable if est.get(field) is not None]
                    row[label+"_r3_recovered_fields"]=" | ".join(recovered)
                    for field in comparable:
                        quantitative_recovery[label][field]["flagged_at_r2"]+=1
                        quantitative_recovery[label][field]["recovered"]+=int(field in recovered)
                row[label+"_r2_jbi"] = baseline.get("grade")
                row[label+"_r3_jbi"] = (response.get("jbi") or {}).get("grade")
                if row[label+"_r2_jbi"] and row[label+"_r3_jbi"]:
                    jbi_changes[label+"_vs_"+prev.lower()][(row[label+"_r2_jbi"],row[label+"_r3_jbi"])] += 1
                for k in ("contrast","population","exposure_measurement","adjustment"):
                    row[label+"_"+k] = est.get(k)
                row[label+"_strata_count"] = len(response.get("estimates",[]))
            if a["decision"] == b["decision"] == "INCLUDE":
                jbi[(row["luna_r3_jbi"],row["haiku_r3_jbi"])] += 1
            if a["decision"] == b["decision"] == "INCLUDE":
                descriptors = ("population","exposure_measurement","contrast","adjustment")
                differences_in_text = [key for key in descriptors if text(a_est.get(key)) != text(b_est.get(key))]
                row["primary_estimate_alignment"] = "review descriptors" if differences_in_text else "identically described"
                row["differently_worded_descriptors"] = " | ".join(differences_in_text)
                alignment[row["primary_estimate_alignment"]] += 1
                row["primary_secondary_numeric_match"] = compare_selections(a,b,a_est,b_est)
                primary_secondary[row["primary_secondary_numeric_match"]] += 1
            for field in COMPARISON_FIELDS:
                v,w = a_est.get(field), b_est.get(field)
                row["luna_"+field] = v
                row["haiku_"+field] = w
                result = category(v,w,field) if a["decision"] == b["decision"] == "INCLUDE" else "ineligible on one or both tracks"
                row[field+"_comparison"] = result
                for label, est in (("luna",a_est),("haiku",b_est)):
                    evidence = (est.get("evidence") or {}).get(field) or {}
                    row[label+"_"+field+"_source"] = " | ".join(str(evidence[k]) for k in ("component","location","snippet") if evidence.get(k))
                differences[field][result] += 1
            pairs.append(row)
    fields = ["pmid","context_id","exposure","cancer","luna_decision","haiku_decision","luna_reason","haiku_reason"]
    for lane in ("luna","haiku"):
        fields.extend(lane+"_"+k for k in ("r2_jbi","r3_jbi","r2_flagged_fields","r3_recovered_fields","contrast","population","exposure_measurement","adjustment","strata_count"))
        fields.extend(lane+"_"+k for k in ("ci_from_p","p_from_ci","excluded_reported_p","excluded_p_reason"))
    fields.extend(("primary_estimate_alignment","differently_worded_descriptors","primary_secondary_numeric_match"))
    for k in COMPARISON_FIELDS:
        fields.extend(("luna_"+k,"haiku_"+k,k+"_comparison","luna_"+k+"_source","haiku_"+k+"_source"))
    write_csv("field_comparison.csv",fields,pairs)
    write_csv("article_status.csv",list(status_rows[0]),status_rows)
    totals = all_receipts()
    grades={"Fair":0,"Moderate":1,"Good":2}
    jbi_agreement={
        "same_grade":sum(n for (left,right),n in jbi.items() if left==right),
        "luna_higher":sum(n for (left,right),n in jbi.items() if grades[left]>grades[right]),
        "haiku_higher":sum(n for (left,right),n in jbi.items() if grades[left]<grades[right]),
    }
    summary = {"cohort_articles":len(cohort), "cohort_contexts":sum(len(a["contexts"]) for a in cohort),
               "cohort_r2_reasons":dict(Counter(row["r2_reason"] for row in status_rows)),
               "r2_survivor_coverage":coverage(status_rows),
               "paired_articles":sum(s["paired_review_status"]=="paired" for s in status_rows), "paired_contexts":len(pairs),
               "articles_cleaned":sum(s["source_files_deleted"] is True for s in status_rows),
               "paired_supplements":{"articles_with_supplement_files":articles_with_supplements,
                                     "distinct_files_within_articles":supplemental_files},
               "retrieval_status":dict(status_counts),"primary_estimate_descriptor_alignment":dict(alignment),"primary_estimate_fields":differences,
               "article_stages":dict(Counter(s["current_stage"] for s in status_rows)),
               "primary_secondary_matching":dict(primary_secondary),
               "decision_pairs":{str(k):v for k,v in decisions.items()},"jbi_grade_pairs":{str(k):v for k,v in jbi.items()},
               "r3_jbi_agreement":jbi_agreement,
               "article_comparison":compare_articles(pairs),
               "quantitative_recovery_from_r2":quantitative_recovery,
               "quantitative_completion": {**completion, "estimates_checked": estimates_checked,
                                           "primary_estimates": dict(completed_primary), "sample_sizes_derived": 0,
                                           "p_exclusion_reasons": dict(p_exclusions)},
               "jbi_change_from_r2":{m:{str(k):v for k,v in c.items()} for m,c in jbi_changes.items()},
               "publisher_browser_pmids":len(visits),"cost_by_model":totals,"gateway_reported_usd":str(sum((Decimal(x["reported_cost_usd"]) for x in totals.values()), Decimal(0))),
               "gateway_cost_unreported_attempts":sum(x["unreported_cost_calls"] for x in totals.values()),
               "codex_subagent_billing":"itemized charges unavailable in this session"}
    store(RUN/"run_summary.json",summary)
    write_comparison_summary(summary)
    from assemble_extractions import assemble
    combined=RUN/"paired_extractions.jsonl"
    assemble(RUN,combined)
    print(json.dumps({k:summary[k] for k in ("cohort_articles","paired_articles","paired_contexts","articles_cleaned",
                                             "retrieval_status","gateway_reported_usd","gateway_cost_unreported_attempts")},indent=2))


if __name__ == "__main__":
    main()
