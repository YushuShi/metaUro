"""Map a structured measurement label or an estimate's measurement text to a view.

The dietary view is for food and beverage intake. A total combining dietary
and supplemental sources cannot be separated from the text of the estimate.
Keep those totals as mixed. Reserve unclear for evidence with no definite type.
"""
import re


_SUPPLEMENT = re.compile(
    r"\b(?:supplements?|supplementation|supplemental|capsules?|tablets?|pills?|multivitamins?)\b"
)
_SPECIMEN = re.compile(
    r"\b(?:serum|plasma|biospecimens?|biomarkers?|blood(?! pressure)|toenails?|adipose|"
    r"erythrocytes?|urine|urinary(?! bladder| tract)|circulating|saliva|salivary)\b"
)
_FOOD = re.compile(
    r"\b(?:diet|dietary|foods?|beverages?|ffq|dhq|24[- ]hour recall|servings?|drinking|"
    r"drinks?|alcohol(?:ic)?(?!-extracted)|beer|wine|liquor|spirits|milk|cheese|yogh?urt|dairy|"
    r"tea|coffee|meat|sweeteners?|saccharin|energy from fat|cream|lactose)\b"
)
_MIXED = re.compile(
    r"\b(?:diet(?:ary)?|foods?)\b(?! supplements?\b).{0,50}?(?:\b(?:and|plus|including)\b|[+&/])"
    r".{0,55}?\b(?:supplement\w*|multivitamins?)\b|"
    r"\bsupplement\w*\b.{0,32}?(?:\b(?:and|plus)\b|[+&/]).{0,25}?\b(?:diet(?:ary)?|foods?)\b|"
    r"\b(?:food|diet)\w*\b.{0,50}, (?:individual )?\w+ supplements\b|"
    r"\binclud(?:ing|es?) supplements?\b|"
    r"\bsupplement (?:use )?(?:was )?included\b|"
    r"\bsupplement use\b.{0,50}\bused to update\b"
)
# Remove incidental mentions, leaving the affirmative measurement intact.
# A trial's assignment, adjustment variables and other procedures can refer to
# a different exposure from the one used for the current estimate.
_BACKGROUND = re.compile(
    r"\b(?:(?:before|prior to|preceding) (?=.{0,32}\bsupplement)|(?:un)?adjusted for|"
    r"adjusting for|controlling for|stratified by|separate from|exclud(?:es?|ed|ing)|"
    r"except|without|not including|not an?|not from|(?:not|no) supplement\w*)\b[^;,.]*|"
    r"\b(?:supplemental|supplementary) (?:tables?|figures?|appendix|materials?)\b|"
    r"\b(?:the )?supplement (?:lists|reports|shows)\b[^;.]*|"
    r"\b(?:did not include|not counting|did not count|no use of) (?:\w+ ){0,4}supplements?\b|"
    r"\b(?:supplement\w*|multivitamins?)\b[^;,.]{0,55}?\b(?:not (?:included|considered|"
    r"analy[sz]ed|assess\w*|measured|used|reported)|excluded|unavailable|"
    r"(?:assessed|measured|reported) separately)\b"
)
_UNCERTAIN = re.compile(
    r"\b(?:unspecified|unknown|unclear)\b.{0,20}\bsupplement\w*\b|"
    r"\bsupplement\w*\b.{0,24}\b(?:not specified|unspecified|unknown|unclear)\b|"
    r"\bwhether supplements? (?:were |was )?included\b"
)


def classify_measurement(text):
    """Return one canonical type for a single exposure contrast, never a whole article."""
    value = " ".join(str(text or "").casefold().replace("_", " ").split())
    if value in {"dietary intake", "whole food", "self-report", "self report", "recall", "questionnaire"}:
        return "dietary_intake"
    if value == "mixed":
        return "mixed"
    if value in {"", "na", "mixed or unclear", "unclear"}:
        return "unclear"

    # Separate an assigned intervention from a marker taken before/after it.
    # A randomized study alone says nothing about how it measured this exposure.
    value = _BACKGROUND.sub(" ", value)
    if _UNCERTAIN.search(value):
        return "unclear"
    if _MIXED.search(value):
        return "mixed"
    primary = value.strip(" ;,.").split(";", 1)[0]
    if _SPECIMEN.search(primary):
        if re.search(r"\bcombined\b", primary) and _FOOD.search(primary):
            return "mixed"
        if re.search(r"\bsupplement(?:ation| use)? (?:within|among|versus placebo)\b", primary):
            return "supplement"
        return "human_biospecimen"
    if _SUPPLEMENT.search(primary) or re.search(r"\bprotein isolate (?:arms?|intervention)\b", primary):
        return "supplement"
    if _FOOD.search(primary) or re.search(r"\b(?:intake|consumption|questionnaires?|recall)\b", primary):
        return "dietary_intake"
    if _SUPPLEMENT.search(value) or re.search(r"\b(?:assigned|assignment|randomi[sz]ed)\b.*\bplacebo\b", primary):
        return "supplement"
    if _SPECIMEN.search(value):
        return "human_biospecimen"
    return "unclear"


def classify_extraction(extraction):
    """Resolve one estimate, including rows with a legacy intake default.

    The actual contrast and measurement evidence outrank a generic label. Use
    only estimate-specific fields, never the abstract, title or trial design.
    """
    raw = extraction.get("exposure_measurement_type") or extraction.get("exposure_measurement")
    current = classify_measurement(raw)
    if extraction.get("measurement_revision"):
        return current
    original = extraction.get("exposure_measurement_type_original")
    if original and classify_measurement(original) != "unclear":
        current = classify_measurement(original)
    evidence = extraction.get("evidence") or extraction.get("extraction_evidence") or {}

    def excerpt(name):
        field = evidence.get(name) if isinstance(evidence, dict) else None
        return field.get("excerpt") if isinstance(field, dict) else field

    support = str(excerpt("exposure_measurement") or
                  extraction.get("exposure_measurement_supporting_text") or "").casefold()
    subtype = classify_measurement(extraction.get("exposure_subtype"))
    specific = {"supplement", "human_biospecimen", "mixed"}
    # A trial can compare an active supplement with placebo *within* strata
    # of baseline plasma levels. The stratifier is not the exposure.
    for text in (extraction.get("comparison_type"), excerpt("comparison")):
        core = re.split(r"\b(?:within|among|stratified by)\b", str(text or "").casefold(), 1)[0]
        if re.search(r"\b(?:versus|vs\.?) placebo\b", core) and (
                "active " in core or "supplement" in {current, subtype, classify_measurement(support)}):
            return "supplement"
        contrast = classify_measurement(core)
        if contrast in specific:
            return contrast
        if contrast == "dietary_intake" and re.search(r"\b(?:dietary|foods?|diet)\b", core):
            return contrast

    # A general instrument inventory, or independent dietary and supplement
    # estimates, does not establish that the two sources were added together.
    if re.search(r"\b(?:information on|data on|questions? (?:on|about))\b.*\b(?:smoking|"
                 r"socioeconomic|physical activity)\b|\band (?:data|information) on "
                 r"supplement\w*\b|\bindependently\b", support):
        support = ""
    measured = classify_measurement(support)
    if measured == "human_biospecimen" and re.search(r"[,;] (?:baseline )?dietary\b", support):
        measured = "unclear"
    if measured in specific:
        return measured
    # A food-frequency questionnaire alone can also record supplements.
    # Require explicit food evidence to overturn a specific structured label.
    if measured == "dietary_intake" and re.search(r"\b(?:dietary|foods?|diet)\b", support):
        if current not in specific and subtype not in specific:
            return measured
        if re.search(r"\b(?:only|excluding|without|not included|excluded)\b", support):
            return measured
    if current in specific:
        return current
    if subtype in specific:
        return subtype
    if current == "dietary_intake":
        return current
    if extraction.get("exposure_classification_ambiguous"):
        return "unclear"
    return measured
