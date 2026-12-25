"""The intake view groups estimates without rewriting their source measurements."""
import re
from collections.abc import Mapping


# "mixed" can also be a joint score of intake and a biological measurement.
# Use the exposure contrast, not the article title, outcome or other covariates.
_SPECIMEN = re.compile(
    r"\b(?:biomarkers?|biospecimens?|plasma|serum|circulating|erythrocytes?|"
    r"blood(?! pressure)|urine|urinary(?! tract| bladder)|toenails?|adipose|salivary)\b", re.I)
_INTAKE = re.compile(
    r"\b(?:intakes?|foods?|diet(?:ary)?|beverages?|supplements?|supplemental|"
    r"supplementation|multivitamins?|consumption|ffq)\b|"
    r"(?:[mμµu]?g|mcg|iu)\s*/\s*(?:day|d|wk|week)\b", re.I)


def is_intake_estimate(row):
    """Include dietary, supplement and joint intake measures, never biomarkers.

    Called on individual estimates before pooling. Never infer membership from
    another estimate in the same publication or from an exposure name.
    """
    kind = str(row.get("exposure_measurement_type", "")).strip().lower()
    if kind in {"dietary_intake", "supplement"}:
        return True
    if kind != "mixed":
        return False
    fields = [row.get(k) for k in ("exposure_measurement_supporting_text", "comparison_type",
                                   "comparison_group", "unit", "exposure_subtype")]
    support = row.get("extraction_supporting_text")
    if isinstance(support, Mapping):
        fields.extend(support.get(k) for k in ("comparison", "exposure_measurement", "exposure_definition"))
        # Some legacy tables identify total intake only in the effect column.
        if not any(isinstance(x, str) and _INTAKE.search(x) for x in fields):
            fields.append(support.get("effect_size"))
    contrast = " ".join(x.replace("_", " ") for x in fields if isinstance(x, str))
    if _SPECIMEN.search(contrast):
        return False
    return bool(_INTAKE.search(contrast))

