"""Regression checks for measurement mode, independent of article and nutrient IDs."""
from pathlib import Path

import pytest

from measurement_classification import classify_measurement


@pytest.mark.parametrize("measurement", [
    "Dietary lycopene intake estimated from the quantitative FFQ and food-composition data; "
    "supplements were not included.",
    "Dietary calcium from all dietary sources, excluding supplements; energy-adjusted.",
    "Dietary vitamin E intake, excluding multivitamin and individual supplement users.",
    "Retinol from food sources alone (no supplements), age-stratified estimate.",
    "Vitamin C intake via food frequency questionnaire, adjusted for supplement use",
    "Dietary folate from an FFQ, not a separately reported folic-acid supplement measure.",
    "Milk consumption in g/week, assessed by FFQ; the supplement lists whole and skimmed milk.",
    "Food sources of calcium (Supplemental Table 3)",
    "Urinary bladder cancer, exposure estimated from dietary intake",
    "No supplements; frequency of vegetable consumption from a questionnaire",
    "Dietary vitamin D, supplement use was measured separately.",
    "Consumption of tea in a randomized dietary intervention",
    "Self-reported weekly alcohol dose",
    "Dairy products, grams per day",
    "dietary_intake",
])
def test_dietary_measurement_does_not_depend_on_incidental_supplement_mentions(measurement):
    assert classify_measurement(measurement) == "dietary_intake"


@pytest.mark.parametrize("measurement", [
    "Serum lycopene concentration from a non-fasting sample obtained at programme entry "
    "before supplement consumption.",
    "Plasma vitamin C measured prior to supplementation",
    "Baseline serum α-tocopherol in a randomized placebo-controlled trial",
    "Prediagnostic circulating cobalamin, categorized in quintiles",
    "Urinary genistein concentration adjusted for creatinine output",
    "circulating_biomarker", "human_biospecimen", "human_biomarker",
])
def test_specimens_and_legacy_biomarker_types(measurement):
    assert classify_measurement(measurement) == "human_biospecimen"


@pytest.mark.parametrize("measurement", [
    "Current vitamin E supplement use at baseline, separate from total dietary-plus-supplemental intake.",
    "Oral lycopene supplement, 4 mg twice daily; serum lycopene was measured during follow-up",
    "Randomized selenium supplementation; stratified by baseline plasma selenium.",
    "Randomized beta-carotene supplementation within the lowest baseline plasma β-carotene quartile.",
    "Random assignment to beta-carotene, 50 mg every other day, versus placebo.",
    "Questionnaire on use of dietary supplements",
    "Baseline supplemental intake reported by FFQ",
    "Capsules of vitamin C taken daily",
    "Soy protein isolate arms: SPI+ (40 g/day) and alcohol-extracted SPI− (40 g/day)",
    "supplement",
])
def test_true_supplement_contrasts(measurement):
    assert classify_measurement(measurement) == "supplement"


@pytest.mark.parametrize("measurement", [
    "FFQ estimates of total vitamin E intake from foods and supplements",
    "Combined plasma and dietary carotenoid score",
    "Total calcium intake (dietary plus supplemental).",
    "Vitamin E from foods and multivitamins",
    "Total selenium intake, including supplements",
    "mixed",
])
def test_combined_sources_do_not_enter_dietary_only(measurement):
    assert classify_measurement(measurement) == "mixed"


@pytest.mark.parametrize("measurement", [
    None, "", "unclear", "mixed_or_unclear", "not reported", "Randomized trial",
    "Vitamin C intake; supplement inclusion is not specified.",
    "FFQ-assessed calcium intake; the table does not state whether supplements were included.",
])
def test_insufficient_evidence(measurement):
    assert classify_measurement(measurement) == "unclear"


def test_publisher_classifies_each_contrast_separately(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "automation/independent_r3"))
    from publish_adjudication import display_measurement

    record = {"estimates": [
        {"exposure_measurement": "Dietary gamma-tocopherol; supplements were not included."},
        {"exposure_measurement": "Supplemental vitamin E use (yes/no)"},
        {"exposure_measurement": "Serum vitamin E before supplement use"},
    ]}
    assert [display_measurement(v) for v in record["estimates"]] == [
        "dietary_intake", "supplement", "human_biospecimen",
    ]


def test_existing_default_is_only_a_fallback():
    from automation.publish_measurement import classify

    defaults = {"green_tea"}
    row = {"Direct Exposure": "Green tea", "exposure_measurement_type": "unclear",
           "combined_source": "adjudicated_journal_r3"}
    assert classify(row, None, defaults)["source"] == "exposure_default"
    row["exposure_measurement_supporting_text"] = "Green tea extract capsules versus placebo"
    assert classify(row, None, defaults)["classification"] == "supplement"
    row["exposure_measurement_type"] = "supplement"
    assert classify(row, None, defaults)["classification"] == "supplement"


def test_legacy_decisions_keep_two_measurements_for_the_same_article():
    import csv
    from automation.publish_measurement import LEGACY, classify

    with LEGACY.open() as stream:
        decisions = [d for d in csv.DictReader(stream) if d["pmid"] == "22086884"]
    assert len({d["effect_id"] for d in decisions}) == 2
    resolved = set()
    for decision in decisions:
        row = {"Direct Exposure": "Vitamin D", "exposure_measurement_type": decision["previous"]}
        change = classify(row, decision, set())
        resolved.add(change["classification"] if change else decision["previous"])
    assert resolved == {"dietary_intake", "human_biospecimen"}
