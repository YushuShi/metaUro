"""Check the fixed December follow-up separately from future monthly releases."""
import json
import math
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BATCH = ROOT/"updates/independent_r3/2026-12-15"
VERSION = "r3-followup-2026-12-15"

def read(path):
    return json.loads(path.read_text())

def test_coverage_distinguishes_the_three_main_texts():
    status=read(BATCH/"article_status.json")
    assert status["journal_r3_before"]==721
    assert status["journal_r3_including_main_text_only"]==725
    assert len(set(status["remaining_without_journal_r3"]))==941-725
    assert len(status["articles"])==4
    assert sum(r["components_unverified"] for r in status["articles"].values())==3
    assert all(r["removed_after_both_extractions"] for r in read(BATCH/"cleanup.json"))

@pytest.mark.parametrize("pid,measure,value,lower,upper,trend",[
    ("11159145","IRR",1.63,1.08,2.47,.13),("23775870","OR",.97,.74,1.27,.846)])
def test_both_reviewers_confirmed_contrast_and_no_trend_substitution(pid,measure,value,lower,upper,trend):
    expected=(measure,value,lower,upper)
    reviews=read(BATCH/"independent_reviews.json")[pid]["reviews"]
    assert set(reviews)=={"luna","haiku"}
    for review in reviews.values():
        r=review["assessment"]["results"][0]
        e,=[item for item in r["estimates"] if item["primary"]]
        assert tuple(e[k] for k in ("effect_type","effect_size","ci_lower","ci_upper"))==expected
        assert e["p_value"] is None
        assert e["total_n"] is None
    r,=[r for r in read(BATCH/"decisions.json") if r["pmid"]==pid]
    primary=r["estimates"][0]
    assert primary["total_n"] is None and r["poolable"]
    assert primary["p_value"]!=trend
    assert math.isclose(primary["standard_error"],math.log(upper/lower)/3.919927969080108)
    assert math.isclose(primary["p_value"],math.erfc(abs(math.log(value))/primary["standard_error"]/math.sqrt(2)))
    assert "Wald" in primary["p_value_method"]

def test_ecological_associations_never_become_ratios():
    rows=[r for r in read(BATCH/"decisions.json") if r["pmid"] in {"20150635","33283531"}]
    assert len(rows)==3
    for r in rows:
        e=r["estimates"][0]
        assert e["total_n"] is None and not r["poolable"]
        assert e["ci_lower"] is None and e["ci_upper"] is None
        assert r["human_review_rows"]
        if r["pmid"]=="33283531":
            assert e["country_count"]==170
            val,se=(.10,.05) if r["exposure"]=="Alcohol" else (.11,.03)
            assert (e["effect_size"],e["standard_error"])==(val,se)
            assert "slope" in e["standard_error_scale"]

@pytest.mark.parametrize("mode",["yes","no"])
def test_all_five_selected_in_combined_views(mode):
    for scope,disease,exposure,pm,point,n in [
        ("metaPee","bladder_cancer","alcohol","11159145",1.63,None),
        ("metaPee","bladder_cancer","processed_meat_intake","23775870",.97,None),
        ("metaPee","bladder_cancer","anti_inflammatory_diet","41914981",.74,79292),
        ("metaPee","kidney_and_renal_pelvis_cancer","iron","12670522",1.12,72),
        ("MetaVir","prostate_cancer","vitamin_d","26047130",1.53,None)]:
        root=ROOT/"updates"/scope/"versions"/VERSION/"files"
        mode_root=root/"Subexposure_results"/mode if scope=="MetaVir" else root/"combined/provisional_ui/subexposure_views"/mode/"Cached_results"
        data=read(mode_root/exposure/(disease+"_incidence_true_core.json"))
        row,=[r for r in data["all_studies"] if str(r["PMID"])==pm]
        assert row["Settings Pooling Selected"] is True
        assert row["Sample Size"]==n and row["Effect Size"]==point
        if pm=="26047130":
            assert "Table 2" not in str(row["extraction_supporting_text"])
            assert row["human_adjudication"]["review_id"]=="metaVir-0331"
        if pm=="41914981":
            other,=[r for r in data["all_studies"] if r["PMID"]=="27693878" and r["Settings Pooling Selected"]]
            assert math.isclose(other["Effect Size"],1/1.97)
