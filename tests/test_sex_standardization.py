import math
import pandas as pd
import pytest
from automation.estimate_preference import selected
from automation.sex_standardization import assign_views, request_frame, standardize


def row(gender, rr=1, **kwargs):
    return {"PMID": "17", "Gender": gender, "Study": "Test [PMID: 17]", "Effect ID": gender,
            "Effect Size": rr, "Lower CI": rr/2, "Upper CI": rr*2, "Effect Type": "OR",
            "Cases": 10, "Sample Size": 100, "Quality Score": "Good",
            "context_id": "17|Tea|Bladder cancer", **kwargs}


def convert(x, measure, p):
    return x / (1 + p * (x - 1)) if measure == "OR" and p else x


def build(rows):
    assign_views(rows, lambda r: True, {"male": .2, "female": .1}, convert)
    return rows


def view(rows, sex, male=.2, female=.1):
    def resolve(_, disease, subcategory, opts):
        return {"p0": {"male": male, "female": female}[opts["sex"]]}
    current = request_frame(pd.DataFrame(rows), dict(settings=dict(sex=sex), sex_catalog={}, disease="Bladder"),
                            resolve, convert)
    return [r for r in current.to_dict("records") if selected(r)]


def test_published_combined_precedes_synthesis_and_falls_back_for_missing_sex():
    rows = build([row("Mixed", .82), row("Male", .72, subexposure_pooling_selected=False)])
    assert len(rows) == 2
    for sex, rr in (("both", .82), ("female", .82), ("male", .72)):
        assert [r["Effect Size"] for r in view(rows, sex)] == [rr]


@pytest.mark.parametrize("label,requests", [
    ("Female", {"female", "both"}), ("Male", {"male", "both"}),
    ("Mixed", {"male", "female", "both"}), ("NA", {"male", "female", "both"}),
    (None, {"male", "female", "both"})])
def test_single_available_result(label, requests):
    for mode in ("male", "female", "both"):
        assert len(view(build([row(label)]), mode)) == int(mode in requests)


def test_one_to_one_standardization_and_setting_changes():
    rows = build([row("Male", 2), row("Female", .5)])
    assert len(rows) == 3
    assert sum(map(selected, rows)) == 1
    male_risk = .2 * 2 / (1 + .2)
    female_risk = .1 * .5 / (1 - .05)
    both, = view(rows, "both")
    assert both["Sample Size"] == 200 and both["Cases"] == 20
    assert both["Effect Size"] == pytest.approx((male_risk + female_risk)/(.2 + .1))
    assert both["Effect Type"] == "RR"
    assert [r["Effect Size"] for r in view(rows, "male")] == [2]
    assert [r["Effect Size"] for r in view(rows, "female")] == [.5]
    assert view(rows, "both", .1, .2)[0]["Effect Size"] != both["Effect Size"]
    subtype, = view(rows, "both", None, None)
    assert subtype["Effect Size"] == pytest.approx(1.25)
    assert subtype["SE"] == pytest.approx(math.hypot(2, .5)/2.5 * math.log(4)/3.92)
    assert subtype["Lower CI"] < 1.25 < subtype["Upper CI"]


def test_different_source_or_unavailable_stratum_never_combined():
    for args in ({"display_only": True}, {"policy_poolable": False},
                 {"context_id": "17|Tea|Renal cell carcinoma"},
                 {"exposure_measurement_type": "human_biospecimen"},
                 {"independent_population_id": "separate"}):
        assert len(build([row("Male"), row("Female", **args)])) == 2


def test_study_denominator_is_counted_once_and_cis_not_reused():
    rows = build([row("Male", .7, PMID="18420355"), row("Female", .7, PMID="18420355")])
    assert rows[-1]["Sample Size"] == 100 and rows[-1]["Cases"] == 10
    assert rows[-1]["Lower CI"] != rows[0]["Lower CI"]
