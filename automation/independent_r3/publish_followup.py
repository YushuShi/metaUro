"""Publish the 2026-12-15 main-text follow-up as a new overlay on V2."""
import argparse
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
import json
import math
from pathlib import Path

import publish_adjudication as native
import refresh_adjudicated_caches as recalc
from review_policy import crosses_fair
from apply_adjudication import compatible_ratio, primary, WALD
from automation.sync_sources import assembled_source, read, write, sha, allowed, load_overlay

ROOT = native.ROOT
VERSION = "r3-followup-2026-12-15"
BASE = "6f6a80f5138ef932e5e5606ba954f4474ab59b5c"
BATCH = ROOT / "updates/independent_r3/2026-12-15"
HISTORY = ROOT / "updates/independent_r3/2026-12-06"
AUDIT = ROOT / "evidence-revisions" / VERSION
PARENT = {"metaPee":"9ec26b4d725e9d859f738f2c62dda0e03144bdad2c1018c982729dad4484b04e",
          "MetaVir":"0370ea09a8ccd427ddc0a006d3e8c11e3bcfe66d493f32a09b5ba50600e89917"}
PMIDS = ("11159145","20150635","23775870","33283531")
RATIOS = {"11159145": ("IRR",1.63,1.08,2.47), "23775870": ("OR",.97,.74,1.27)}
native.VERSION = recalc.VERSION = VERSION
recalc.BATCH = BATCH

def export(run):
    reviews = {}
    receipts = []
    for p in PMIDS:
        folder = run/"results"/p
        pair = read(folder/"paired.json")
        if not pair or pair["pmid"] != p:
            raise ValueError("No paired review for "+p)
        lanes = {}
        for name in pair["results"]:
            review = read(folder/name)
            lane = review["reviewer"]
            if review["source_and_prompt_signature"] != pair["source_and_prompt_signature"]:
                raise ValueError("Inconsistent sources")
            if {c["context_id"] for c in pair["contexts"]} != {r["context_id"] for r in review["assessment"]["results"]}:
                raise ValueError("Context mismatch")
            lanes[lane] = {k:review[k] for k in ("model","assessment","evidence_checks")}
        if set(lanes) != {"luna","haiku"}:
            raise ValueError("Expected both reviewers")
        reviews[p] = {"source":read(folder/"source.json"), "reviews":lanes}
    from check_followup_tables import DIGEST
    for lane in ("luna","haiku"):
        source, = (run/"results/33283531").glob("33283531-"+lane+"-table2-*.json")
        check = read(source)
        result = check["response"]
        if (check["model"] != reviews["33283531"]["reviews"][lane]["model"] or result["ci_reported"]
                or result["individual_ratio"] or result["participant_n"] is not None):
            raise ValueError("Unexpected RCC incidence table result")
        for field,beta,se,pvalue in (("alcohol",.10,.05,"0.044"),("processed_meat",.11,.03,"<0.001")):
            original = result[field]
            if (original["beta"],original["se"],str(original["p"])) != (beta,se,pvalue):
                raise ValueError("Unexpected slope in Table 2")
        reviews["33283531"].setdefault("table_validation",{})[lane]=check
    reviews["33283531"]["table_source"] = {
        "url":"https://www.tandfonline.com/doi/epdf/10.1080/01635581.2020.1856388",
        "sha256":DIGEST,"pages":[3,4],"source":"Original publisher PDF, Tables 1–2",
        "material":"Main article and verified tables. Supplementary File S1 unavailable."}
    for path in sorted((run/"receipts").glob("*.json")):
        r = read(path)
        if r["request_key"].split("-")[0] not in PMIDS:
            continue
        receipts.append({k:v for k,v in r.items() if k not in ("safe_headers","endpoint_path")})
    billed = {lane:sum(Decimal(r["gateway_cost_usd"]["total"]) for r in receipts
                      if r["reviewer"] == lane and r["gateway_cost_usd"]["total"] is not None)
              for lane in ("luna","haiku")}
    if not all(any(r["request_key"].startswith(p+"-"+lane+"-") and r.get("http_status")==200
                   and r["reasoning_effort_requested"]=="xhigh" and r.get("model_returned")==reviews[p]["reviews"][lane]["model"]
                   for r in receipts) for p in PMIDS for lane in billed):
        raise ValueError("Missing successful gateway receipt")
    write(BATCH/"independent_reviews.json", reviews)
    write(BATCH/"costs.json", {"gateway_usd":str(sum(billed.values())),
        "by_reviewer_usd":{k:str(v) for k,v in billed.items()},
        "calls_without_reported_cost":sum(r["gateway_cost_usd"]["total"] is None for r in receipts),
        "receipts":receipts})

def project(source, assembled, stage):
    """Replace only matching contexts in their existing disease and exposure views."""
    import targeted_pooling as target
    decisions = {r["context_id"]:r for r in read(BATCH/"decisions.json") if r["scope"] == source}
    prior = {}
    for rel in target.SCREENING[source]:
        old = read(assembled/rel)
        if not prior:
            prior = {r["context_id"]:r for r in old["results"] if r["context_id"] in decisions}
        if not set(decisions) <= {r["context_id"] for r in old["results"]}:
            raise ValueError("Expected all follow-up contexts in "+rel)
        packet = native.update_screening(old, decisions, source)
        for row in packet["results"]:
            cid = row["context_id"]
            if cid not in decisions:
                continue
            r = decisions[cid]
            row["pre_followup"] = {k:row.get(k) for k in ("needs_full_text","pooling_reason","poolability_reason",
                "missing_key_fields","invalid_key_fields","full_text_status","parallel_r3_gate_reasons")}
            row.update(needs_full_text=False, full_text_eligible=False, full_text_status=row["final_status"],
                       screen_layer="full_text", third_round_status="COMPLETED", full_text_coverage=r["coverage"],
                       material_follow_up=r["material_follow_up"], policy_poolable=r["poolable"],
                       scientific_pooling_eligible=r["poolable"], r3_wald_poolable=r["poolable"],
                       pooling_reason=r["reason"], poolability_reason=r["reason"], invalid_key_fields=[],
                       parallel_r3_gate_reasons=[], missing_key_fields=[k for k in ("total_n","effect_type","effect_size","ci_lower","ci_upper")
                       if row["extraction"] and row["extraction"].get(k) is None])
            if row["extraction"]:
                row["extraction"]["total_n_basis"] = r["sample_size_note"]
        write(stage/rel, packet)
        del packet, old
    changed = {}
    roots = ["combined"] + (["Subexposure_results"] if source == "MetaVir" else [])
    for folder in roots:
        for path in sorted((assembled/folder).rglob("*_incidence_true_*.json")):
            rel = path.relative_to(assembled)
            if not allowed(str(rel)) or "sample_size" in rel.parts or "_archive" in rel.parts:
                continue
            if not any(cid.encode() in path.read_bytes() for cid in decisions):
                continue
            packet = read(path)
            if packet.get("canonical_track") != "combined":
                continue
            updated = []
            hits = []
            for row in packet.get("studies",[]):
                cid = native.screen_record_id(row)
                if cid not in decisions:
                    updated.append(row)
                    continue
                if cid in hits:
                    raise ValueError("Ambiguous old evidence in "+str(rel))
                hits.append(cid)
                r = decisions[cid]
                if r["decision"] == "EXCLUDE":
                    continue
                new = native.native_row(r,prior[cid],row)
                for k in ("include_subexposures","subexposure_inherited","subexposure_source","subexposure_projection_id",
                          "disease_hierarchy_inherited","disease_hierarchy_parent_key","Displayed Disease",
                          "Displayed Exposure","Direct Disease","Direct Exposure","exposure_subtype"):
                    if k in row:
                        new[k] = row[k]
                if r["pmid"]=="11159145":
                    new["Gender"] = "Male"
                if r["pmid"]=="23775870":
                    new["Gender"] = "Both"
                for k in ("disease_hierarchy_pooling_selected","subexposure_pooling_selected","disease_scope_pooling_selected"):
                    if k in row or k=="subexposure_pooling_selected":
                        new[k] = r["poolable"]
                        new[k.replace("_selected","_reason")] = r["reason"]
                new.update(pooling_reason=r["reason"], display_only_reason=None if r["poolable"] else r["reason"],
                           full_text_coverage=r["coverage"], material_follow_up=r["material_follow_up"],
                           pool_in_parent_meta_analysis=r["poolable"],pool_in_disease_parent_meta_analysis=r["poolable"])
                if not r["poolable"]:
                    new["Effect Type"] = r["estimates"][0]["effect_type"]
                    new["Primary Estimate"] = False
                updated.append(new)
            if not hits:
                continue
            packet.update(studies=updated,evidence_revision=VERSION)
            packet["screening_stats"]={**(packet.get("screening_stats") or {}),"extracted":len(updated)}
            if "r3_cache_counts" in packet:
                packet["r3_cache_counts"] = {"before":len(updated)+sum(decisions[h]["decision"]=="EXCLUDE" for h in hits),
                                             "after":len(updated)}
            write(stage/rel,packet)
            changed[str(rel)] = hits
    if {cid for cids in changed.values() for cid in cids} != set(decisions):
        raise ValueError("A reviewed comparison was not projected")
    write(BATCH/("projection_"+source+".json"),changed)
    return changed

def resolve():
    """Use matched estimates from the two reviews and retain disagreements for human review."""
    from review_followup import PDF_DIGEST
    paired = read(BATCH/"independent_reviews.json")
    if paired["11159145"]["source"]["source_sha256"] != PDF_DIGEST:
        raise ValueError("Unexpected source for Table 1")
    decisions, differences = [], []
    for p in PMIDS:
        src = paired[p]["source"]
        for item in src["contexts"]:
            cid = item["context_id"]
            left, right = [next(r for r in paired[p]["reviews"][lane]["assessment"]["results"]
                                if r["context_id"]==cid) for lane in ("luna","haiku")]
            def comparison(r):
                est=primary(r)
                return {"decision":r["decision"], "jbi_grade":(r.get("jbi") or {}).get("grade"),
                        "jbi_percent":(r.get("jbi") or {}).get("score_percent"),
                        **{k:est.get(k) for k in ("effect_type","effect_size","ci_lower","ci_upper","ci_level",
                                                  "cases","total_n","p_value")}}
            a,b = comparison(left),comparison(right)
            if p=="33283531":
                # Normalize equivalent descriptions and p-value representations for comparison only.
                for side in (a,b):
                    side["effect_type"]="Unstandardized linear regression coefficient"
                    side["p_value"]=str(side["p_value"])
            diff = {key:{"luna":a[key],"haiku":b[key]} for key in a if a[key]!=b[key]}
            vote = deepcopy(left)
            coverage = "full journal article" if p=="11159145" else "available main text only"
            if p in RATIOS:
                for choice in (a,b):
                    if (choice["decision"]!="INCLUDE" or choice["jbi_grade"] not in {"Moderate","Good"}
                        or choice["ci_level"]!=95 or choice["p_value"] is not None
                        or tuple(choice[k] for k in ("effect_type","effect_size","ci_lower","ci_upper")) != RATIOS[p]):
                        raise ValueError("Unexpected reported ratio "+cid)
            elif p=="33283531":
                expected=.10 if item["exposure"]=="Alcohol" else .11
                if any(choice["effect_size"]!=expected for choice in [a,b]):
                    raise ValueError("Country coefficient mismatch")
            if left["decision"]!="INCLUDE":
                raise ValueError("Revisit provisional review for "+cid)
            estimate=primary(vote)
            estimate["standard_error"]=compatible_ratio(estimate)
            if p in RATIOS:
                se=estimate["standard_error"]
                if not se or estimate["total_n"] is not None:
                    raise ValueError("Check CI and model population")
                estimate.update(p_value=math.erfc(abs(math.log(estimate["effect_size"]))/se/math.sqrt(2)),
                                p_value_method=WALD+" from reported 95% CI, not a reported p-value")
            if p=="11159145":
                reason="Table 1 reports the age- and smoking-adjusted male IRR for ≥30 g/day versus no alcohol. The p-value of 0.13 tests trend."
                missing="No missing component. Table 1 reports person-years, with no contrast-specific participant count."
                note="Analytic N unknown. The 1,324 person-years are subcohort time. There were 102 cases in the exposed category and 517 in the male analysis."
                estimate["exposed_cases"]=102
                estimate["cases"]=517
                estimate["evidence"]["cases"]={"component":"article","location":"p. 39, Data analysis and Table 1, all men",
                                                "snippet":"517 men and 77 women"}
            elif p=="23775870":
                reason="Table 2 gives the adjusted total processed meat OR for at least daily versus less than weekly consumption in all subjects. The p-value of 0.846 tests trend."
                missing="The OR and CI are available. The online supplement might clarify model-specific N and case count, but its contents are unconfirmed."
                note="The 345 cases are in the highest category only. The adjusted model N and total model cases were not stated explicitly."
                estimate.update(cases=None,exposed_cases=345)
                estimate["evidence"].pop("cases",None)
            elif p=="20150635":
                reason="The available country-level milk-protein analysis provides no individual dairy risk ratio. Retained provisionally for display pending exposure classification."
                missing="Table III (122 countries) and Table IV (102 countries) are needed for exact milk-protein coefficients, p-values and model details. CI availability is unknown."
                note="Countries are units of analysis, not participants."
            else:
                reason="An ecological linear regression of national RCC incidence provides a country-level coefficient. It cannot enter a pool of individual risk ratios."
                missing="Supplementary File S1 remains unavailable. The publisher PDF confirms the coefficients, SEs, units and p-values. A model-specific country count is unverified. No individual risk ratio or participant N applies."
                coverage="available main text with verified PDF tables"
                name="alcohol" if item["exposure"]=="Alcohol" else "processed_meat"
                table=paired[p]["table_validation"]["luna"]["response"][name]
                unit="liter of alcohol per person per year" if name=="alcohol" else "gram of processed meat per day"
                estimate.update(contrast="National age-standardized RCC incidence per 100,000 per additional "+unit,
                    exposure_measurement="National mean intake in "+("liters per person per year" if name=="alcohol" else "grams per day"),
                    reported_coefficient_se=table["se"],standard_error=table["se"],
                    standard_error_scale="Unstandardized linear slope",coefficient_p_value=table["p"])
                estimate["evidence"]["standard_error"]={"component":"publisher_pdf","location":"p. 2667, Table 2, SE",
                    "snippet":("Alcohol consumption 0.10 0.05" if name=="alcohol" else "Processed meats 0.11 0.03")}
                vote.update(coverage_note=coverage,material_gaps=[missing])
                note="The study covered 170 countries. Model-specific country N is unconfirmed."
            if p not in RATIOS:
                estimate["effect_type"]="Linear regression coefficient (β)"
                for e in vote["estimates"]:
                    e["country_count"]=e.get("total_n")
                    e["total_n"]=None
                    if "total_n" in e["evidence"]:
                        e["evidence"]["country_count"]=e["evidence"].pop("total_n")
                if compatible_ratio(estimate) is not None:
                    raise ValueError("Ecological coefficient was classified as a ratio")
            estimate["total_n_basis"]=note
            pending = a["decision"] != b["decision"] or crosses_fair(a["jbi_grade"], b["jbi_grade"])
            differences.append({"context_id":cid,"differences":diff,"human_review_pending":pending,
                "resolution":reason, "sample_size_note":note, "missing_material":missing,
                "jbi_basis":"Luna retained per project preference. Both item-level checklists are recorded where available."})
            decisions.append({**item,**vote,"pmid":p,"scope":src["scope"],"reason":reason,"coverage":coverage,
                "poolable":p in RATIOS, "human_review_rows":[cid] if pending else [],
                "material_follow_up":missing,"sample_size_note":note,
                "estimates": [estimate]+[e for e in vote["estimates"] if e is not estimate],
                "title":lookup_title(p)})
    write(BATCH/"decisions.json",decisions)
    write(BATCH/"differences.json",differences)
    baseline=read(HISTORY/"baseline_r3_coverage.json")
    import csv
    with (HISTORY/"article_status.csv").open(encoding="utf-8-sig") as stream:
        old={r["pmid"]:r for r in csv.DictReader(stream)}
    covered=set(baseline["native_review_pmids"]) | {p for p in old if old[p]["paired_review_status"]=="paired"}
    if (covered.intersection(PMIDS) or not set(PMIDS)<=set(baseline["r2_survivors"])
        or len(covered)!=721 or len(set(PMIDS)&old.keys())!=3):
        raise ValueError("Review cohort changed")
    write(BATCH/"article_status.json",{"r2_survivors":len(baseline["r2_survivors"]),
        "journal_r3_before":len(covered),"journal_r3_including_main_text_only":len(covered|set(PMIDS)),
        "journal_r3_without_this_run_partial_sources":len(covered)+1,
        "remaining_without_journal_r3":sorted(set(baseline["r2_survivors"])-covered-set(PMIDS),key=int),
        "articles":{p:{"previous_status":old.get(p,{}).get("current_stage","Outside the 465-article batch"),
        "current_stage":"Both main-text reviews complete" if p in old else "Both full-article reviews complete",
        "source_scope":paired[p].get("table_source",paired[p]["source"])["material"],"components_unverified":p in old,
        "material_follow_up":next(r["material_follow_up"] for r in decisions if r["pmid"]==p)} for p in PMIDS}})

def lookup_title(p):
    from review_followup import ALCOHOL
    if p==ALCOHOL["pmid"]:
        return ALCOHOL["title"]
    return next(a["title"] for a in read(HISTORY/"cohort.json")["records"] if a["pmid"]==p)

def projection(source):
    import targeted_pooling as target
    if read(ROOT/"updates/manifest.json")["sources"][source]["sha256"] != PARENT[source]:
        raise ValueError("Run on the December 7 V2 baseline")
    assembled = assembled_source(ROOT,source)
    stage = ROOT/"updates"/source/"versions"/VERSION/"files"
    changed = project(source,assembled,stage)
    print(source, "R3 cache updates",len(changed),flush=True)
    write(BATCH/("pooling_"+source+".json"),target.apply(source,assembled,stage,VERSION))
    recalc.refresh(source)
    target.seal(source,assembled,stage,VERSION)
    protection = target.verify(source,stage)
    write(BATCH/("verified_"+source+".json"),protection)

def verify_followup(source,stage):
    import targeted_pooling as target
    details = read(BATCH/f"projection_{source}.json")
    for rel,cids in details.items():
        packet = read(stage/rel)
        for cid in cids:
            pid=cid.partition("|")[0]
            rendered=[r for r in packet["all_studies"] if native.screen_record_id(r)==cid]
            if len(rendered)!=1 or bool(rendered[0].get("Settings Pooling Selected")) != (pid in RATIOS):
                raise ValueError(f"Incorrect analysis selection {rel} {cid}")
            if pid in RATIOS:
                expected=RATIOS[pid]
                actual=next(r for r in packet["studies"] if native.screen_record_id(r)==cid)
                if tuple(actual[k] for k in ("Effect Type","Effect Size","Lower CI","Upper CI"))!=expected:
                    raise ValueError(f"Changed source estimate {cid}")
                if actual.get("Sample Size") is not None or actual["SE"] <= 0:
                    raise ValueError(f"Unexpected N or SE {cid}")
    if read(BATCH/f"recalculation_{source}.json")["errors"]:
        raise ValueError("Unresolved meta-analysis errors")
    return target.verify(source,stage)

def bind_provenance(source,stage):
    """Keep previous decisions in the audit trail, separate from current selection."""
    import hashlib
    import targeted_pooling as target
    def vitamin_support(row,screen):
        if row.get("context_id") != "26047130|Vitamin D|Prostate cancer":
            return
        support = row["extraction"]["evidence"] if screen else row["extraction_supporting_text"]
        if "Table 2" not in str(support.get("adjusted_model")):
            return
        previous = row["reviewed_pooling_resolution"]["previous"]
        previous["superseded_table_2_support"]={k:support.pop(k) for k in ("adjusted_model","ci_level")}
        support["ci_level"]=deepcopy(support["total_n_basis"])
        if "95% CI" not in str(support["ci_level"]):
            raise ValueError("Missing Table 1 confidence level")
    for i,rel in enumerate(target.SCREENING[source]):
        packet=read(stage/rel)
        for row in packet["results"]:
            vitamin_support(row,True)
            if row.get("pmid") not in PMIDS or row.get("evidence_revision")!=VERSION:
                continue
            for key in ("decision_authority","combined_decision_authority","subexposure_pooling_selected",
                        "display_only_reason","nonpoolable_status_resolution","combined_accepted_estimate_sources"):
                if key in row:
                    row["pre_followup"][key]=row.pop(key)
            row.update(decision_authority="paired_journal_r3",combined_decision_authority="paired_journal_r3",
                       subexposure_pooling_selected=row["policy_poolable"],
                       display_only_reason=None if row["policy_poolable"] else row["reason"])
        if source=="MetaVir":
            if i==0:
                mapped={r["context_id"]:r for r in packet["results"]}
                digest=hashlib.sha256(json.dumps(mapped,sort_keys=True,ensure_ascii=False,default=str).encode()).hexdigest()
                del mapped
            else:
                packet["authoritative_results_digest"]=digest
        write(stage/rel,packet)
        del packet
    if source=="MetaVir":
        for path in stage.rglob("vitamin_d/*_incidence_true_*.json"):
            packet=read(path)
            for group in ("studies","all_studies"):
                for row in packet.get(group,[]):
                    vitamin_support(row,False)
            write(path,packet)

def install():
    import targeted_pooling as target
    index=read(ROOT/"updates/manifest.json")
    if {k:v["sha256"] for k,v in index["sources"].items()}!=PARENT:
        raise ValueError("Requires the December 7 index")
    write(AUDIT/"previous_overlay_index.json",index)
    for source in PARENT:
        stage=ROOT/"updates"/source/"versions"/VERSION/"files"
        assembled=assembled_source(ROOT,source)
        bind_provenance(source,stage)
        target.seal(source,assembled,stage,VERSION)
        write(BATCH/f"verified_{source}.json",verify_followup(source,stage))
        manifest=load_overlay(ROOT,source)
        for path in sorted(stage.rglob("*")):
            if not path.is_file():
                continue
            rel=str(path.relative_to(stage))
            if not allowed(rel):
                raise ValueError(rel)
            original=ROOT/"sources"/source/rel
            manifest["files"][rel]={"sha256":sha(path),"stored_path":str(path.relative_to(ROOT/"updates"/source)),
                "original_sha256":sha(original) if original.exists() else None, "run_id":VERSION,"source_commit":BASE}
        manifest.update(kind="evidence_scope_revision",run_id=VERSION,new_search_performed=False,
                        new_screening_performed=True,
                        r3_followup={"baseline":index["sources"][source],"path":str(BATCH.relative_to(ROOT)),
                                     "decisions_sha256":sha(BATCH/"decisions.json"),
                                     "pooled_corrections_sha256":sha(BATCH/f"pooling_{source}.json")})
        path=stage.parent/"manifest.json"
        write(path,manifest)
        index["sources"][source]={"manifest":str(path.relative_to(ROOT/"updates")),"sha256":sha(path)}
    write(ROOT/"updates/manifest.json",index)
    for source in PARENT:
        assembled_source(ROOT,source)
    print("Installed updated review and pooling decisions")

def summaries(mode):
    import summary_outputs
    if mode not in {"yes","no"}:
        raise ValueError("Expected subexposure mode")
    for latest in (False,True):
        for source in summary_outputs.SOURCES:
            print(mode,latest,source,flush=True)
            summary_outputs.ensure_current(ROOT,source,mode,keep_latest_cohort=latest)

def finalize():
    from automation.autonomous_monthly import validate_completed_release
    from summary_outputs import input_fingerprint,summary_dir,_current
    for source in PARENT:
        manifest=load_overlay(ROOT,source)
        if manifest["run_id"]!=VERSION:
            raise ValueError("Unexpected overlay")
        for entry in manifest["files"].values():
            if not entry.get("deleted") and sha(ROOT/"updates"/source/entry["stored_path"])!=entry["sha256"]:
                raise ValueError("Source mismatch "+entry["stored_path"])
        verify_followup(source, ROOT/"updates"/source/"versions"/VERSION/"files")
        for mode in ("yes","no"):
            fp=input_fingerprint(ROOT,source,mode)
            for latest in (False,True):
                if not _current(summary_dir(ROOT,source,mode,latest,False),fp,source):
                    raise ValueError("Stale summary files")
    write(BATCH/"manifest.json",{"baseline_release":BASE,"article_count":4,"comparison_count":5,
        "source_coverage":{"journal_pdf":1,"main_text_with_unavailable_materials":3},
        "pooling_corrections_without_new_reviews":3,
        "files":{f.name:sha(f) for f in sorted(BATCH.iterdir()) if f.is_file() and f.name!="manifest.json"}})
    state=read(ROOT/"updates/monthly/state.json")
    parent=read(ROOT/state["manifest_path"])
    for rel,digest in parent["audit_artifact_sha256"].items():
        if sha(ROOT/rel)!=digest:
            raise ValueError("Changed parent audit")
    code=[ROOT/p for p in ("automation/sync_sources.py","summary_outputs.py","study_selection.py",
          "runtime_code/manifest.json","runtime_code/r3_pooling.py","source_worker.py","app.py")]
    code.extend(sorted(Path(__file__).resolve().parent.glob("*.py")))
    write(AUDIT/"release.json",{"schema_version":1,"repository":"metaUro","status":"completed",
        "revision_id":VERSION,"completed_at":datetime.now(timezone.utc).isoformat(),
        "active_overlay_index":read(ROOT/"updates/manifest.json"),
        "parent_monthly":{"manifest_path":state["manifest_path"],"manifest_sha256":state["manifest_sha256"],
                          "run_id":state["run_id"],"cutoff":state["search_through"]["MetaVir"]},
        "parent_audit_artifact_sha256":parent["audit_artifact_sha256"],
        "summary_sha256":{str(f.relative_to(ROOT)):sha(f) for f in sorted((ROOT/"summary").rglob("*"))
                          if f.is_file() and f.suffix in {".json",".xlsx",".pdf"}},
        "code_sha256":{str(f.relative_to(ROOT)):sha(f) for f in code},
        "review_manifest_sha256":sha(BATCH/"manifest.json"),
        "new_search_performed":False,"new_screening_performed":True})
    print(validate_completed_release(ROOT))

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step",choices=("export","resolve","projection","install","summaries","finalize"))
    parser.add_argument("arg",nargs="?")
    args=parser.parse_args()
    if args.step=="export":
        export(Path(args.arg))
    elif args.step=="projection":
        projection(args.arg)
    elif args.step=="summaries":
        summaries(args.arg)
    else:
        {"resolve":resolve,"install":install,"finalize":finalize}[args.step]()
