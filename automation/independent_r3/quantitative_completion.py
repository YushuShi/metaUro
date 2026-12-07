"""Complete R3 uncertainty from evidence for the same effect estimate."""
import math
import re
from statistics import NormalDist
import unicodedata


NORMAL = NormalDist()
RATIO_TYPES = {"or", "rr", "hr", "irr", "odds ratio", "relative risk", "risk ratio",
               "hazard ratio", "incidence rate ratio", "rate ratio"}
LOGISTIC_COEFFICIENTS = {"coefficient_log_odds", "logistic regression coefficient",
                         "logistic regression coefficient (b)"}
NUMBER = r"(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?"
EXACT_P = re.compile(rf"(?:p(?:[ -]?value)?\s*)?=?\s*({NUMBER})", re.I)
P_BOUND_OR_APPROX = re.compile(
    r"\bp(?:\s*[- ]?value)?\s*(?:[<>≤≥≈~]|(?:was\s+)?(?:approximately|about|less than|greater than))"
    r"|[<>≤≥≈~]\s*\.?\d|\b(?:approximately|about)\s*\.?\d", re.I)
TREND = re.compile(r"\b(?:p[ ._-]*(?:value[ ._-]*)?(?:for\s+)?(?:linear\s+)?trend\b"
                   r"|trend[ ._-]*(?:test|p\b|column)|linear trend|trend\s*\(p)", re.I)
JOINT = re.compile(
    r"\b(?:p(?:[ -]?value)?\s+for\s+(?:the\s+)?(?:interaction|heterogeneity|homogeneity|global|overall|nonlinearity)"
    r"|(?:interaction|heterogeneity|homogeneity|global|overall|omnibus|joint|nonlinearity|curvature)"
    r"\s+(?:test|p(?:[ -]?value)?\b)|p(?:[ -]?value)?\s*\(\s*(?:global|overall|interaction|heterogeneity)\s*\)"
    r"|(?:global|omnibus|overall|joint)\s+(?:effect\s+)?(?:test|p[ -]?value)\b"
    r"|\(global\)|across\s+(?:all\s+)?(?:levels|categories|groups)|test\s+for\s+(?:interaction|heterogeneity|homogeneity)|"
    r"log[ -]?rank)\b|\(global\)", re.I)
NON_WALD = re.compile(
    r"\b(?:profile[ -]likelihood|likelihood[ -]ratio|bootstrap\w*|credible interval|bayesian|"
    r"exact (?:test|interval|ci|confidence)|(?:one|1)[ -](?:sided|tailed)|(?:paired |student'?s? )?t[ -]test|"
    r"wilcoxon|fisher'?s? exact|chi[ -]square|χ\s*[2²]|log[ -]?rank|score test|"
    r"likelihood[ -]based|permutation|clopper[ -]pearson)\b", re.I)
CONFIDENCE_LEVEL = re.compile(r"(?<![\d.])(\d{2}(?:\.\d+)?)\s*%\s*(?:ci\b|confidence\s+interval)", re.I)


def evidence_text(evidence, *fields):
    return " ".join(str(evidence.get(field, {}).get(key, "") or "")
                    for field in fields for key in ("location", "snippet"))


def source_location(entry):
    return {key: entry[key] for key in ("component", "location") if entry.get(key)}


def number(value):
    return value if type(value) in (int, float) and math.isfinite(value) else None


def excluded_p(pmid, estimate, evidence, measure):
    p_text = evidence_text(evidence, "p_value")
    p_text = re.sub(r";\s*second value interaction p, not used\b", "", p_text, flags=re.I)
    if TREND.search(p_text):
        return "trend_test"
    if JOINT.search(p_text):
        return "different_hypothesis"
    if number(estimate.get("effect_size")) is None:
        return "no_effect_estimate"
    if pmid == "2377587" and measure == "slope" and "pcc" in p_text.casefold():
        return "test_of_partial_correlation_attached_to_slope"
    if pmid == "18444130" and measure.startswith("incidence proportion"):
        return "between_arm_test_attached_to_single_arm_proportion"
    if pmid == "6134981" and measure == "mean difference" and "paired t test" in str(estimate.get("adjustment") or "").casefold():
        return "log_scale_test_attached_to_raw_mean_difference"
    return None


def effect_scale(measure, source_text):
    if measure in RATIO_TYPES:
        return "log_ratio"
    if measure in LOGISTIC_COEFFICIENTS:
        return "additive"
    if re.search(r"\b(?:wald|normal approximation|z[ -]test)\b", source_text, re.I):
        if measure in {"md", "mean difference", "risk difference", "rd", "beta", "slope"} or measure.startswith("β"):
            return "additive"
    return None


def critical_value(level):
    if level is None or not 0 < level < 100:
        return None
    return -NORMAL.inv_cdf((100 - level) / 200)


def from_ci(estimate, evidence, scale):
    values = [number(estimate.get(key)) for key in ("effect_size", "ci_lower", "ci_upper")]
    if any(value is None for value in values):
        return None
    point, lower, upper = values
    if not lower < point < upper or (scale == "log_ratio" and lower <= 0):
        return None
    source_lower, source_upper = (evidence.get(key, {}).get("component") for key in ("ci_lower", "ci_upper"))
    if not source_lower or source_lower != source_upper:
        return None
    ci_text = evidence_text(evidence, "ci_lower", "ci_upper", "ci_level")
    if NON_WALD.search(ci_text):
        return None
    # A reported level and any explicit levels in the supporting text must agree.
    stated = {float(value) for value in CONFIDENCE_LEVEL.findall(ci_text)}
    level = number(estimate.get("ci_level"))
    if stated and (len(stated) != 1 or (level is not None and level not in stated)):
        return None
    if level is None and stated:
        level = next(iter(stated))
    critical = critical_value(level)
    if not critical:
        return None
    estimate_value, lo, hi = map(math.log, values) if scale == "log_ratio" else values
    half_width = (hi - lo) / 2
    # Reject intervals that are appreciably asymmetric on the test scale.
    tolerance = max(.15 * half_width, min(.01, .25 * half_width))
    if estimate_value == 0 or abs(estimate_value - (hi + lo) / 2) > tolerance:
        return None
    standard_error = half_width / critical
    p_value = math.erfc(abs(estimate_value) / standard_error / math.sqrt(2))
    # Avoid approximations that reverse the conclusion at the reported CI level.
    excludes_null = lo > 0 or hi < 0
    alpha = (100 - level) / 100
    if p_value <= 0 or (not math.isclose(p_value, alpha) and (p_value < alpha) != excludes_null):
        return None
    return p_value, standard_error, level


def interval_from_p(pmid, estimate, evidence, scale):
    if estimate.get("ci_lower") is not None or estimate.get("ci_upper") is not None:
        return None
    p_text = evidence_text(evidence, "p_value")
    # 582494 reports Mantel–Haenszel tests for these sex-adjusted rows.
    if pmid == "582494" or NON_WALD.search(p_text) or P_BOUND_OR_APPROX.search(evidence["p_value"].get("snippet", "")):
        return None
    match = EXACT_P.fullmatch(str(estimate["p_value"]).strip())
    if not match:
        return None
    p_value = float(match[1])
    point = number(estimate.get("effect_size"))
    if point is None or not 0 < p_value < 1 or (scale == "log_ratio" and point <= 0):
        return None
    estimate_value = math.log(point) if scale == "log_ratio" else point
    if estimate_value == 0:
        return None
    p_source, effect_source = (evidence.get(key, {}) for key in ("p_value", "effect_size"))
    if not p_source.get("component") or p_source.get("component") != effect_source.get("component"):
        return None
    # Accept the same row/location or a prose citation that explicitly identifies the same point estimate.
    p_location = p_source.get("location", "").casefold()
    effect_location = effect_source.get("location", "").casefold()
    if not p_location or not effect_location:
        return None
    if estimate["effect_type"].casefold() in LOGISTIC_COEFFICIENTS:
        p_location = p_location.removesuffix(", probability column")
        effect_location = effect_location.removesuffix(", coefficient (b) column")
    if p_location not in effect_location and effect_location not in p_location:
        if not re.search(rf"(?<![\d.]){re.escape(str(point))}(?![\d.])", p_source.get("snippet", "")) and not (
            "each of these rrs" in p_source.get("snippet", "").casefold()
            and re.search(rf"(?<![\d.]){re.escape(str(point))}(?![\d.])", effect_source.get("snippet", ""))
        ):
            return None
    level = number(estimate.get("ci_level"))
    level = 95 if level is None else level
    critical = critical_value(level)
    if not critical or p_value / 2 == 0:
        return None
    standard_error = abs(estimate_value) / -NORMAL.inv_cdf(p_value / 2)
    margin = critical * standard_error
    lower, upper = estimate_value - margin, estimate_value + margin
    if scale == "log_ratio":
        try:
            lower, upper = math.exp(lower), math.exp(upper)
        except OverflowError:
            return None
        if lower <= 0:
            return None
    if not (math.isfinite(lower) and math.isfinite(upper) and lower < point < upper):
        return None
    return lower, upper, standard_error, level


def complete_estimate(pmid, raw):
    """Return the effective result without modifying the signed extraction."""
    estimate = dict(raw)
    evidence = dict(raw.get("evidence") or {})
    estimate["evidence"] = evidence
    if "quantitative_completion" in raw:
        return estimate
    changes = {}
    measure = unicodedata.normalize("NFC", str(raw.get("effect_type") or "")).casefold().strip()
    if raw.get("p_value") is not None:
        reason = excluded_p(pmid, raw, evidence, measure)
        if reason:
            changes["excluded_reported_p"] = {"value": raw["p_value"], "reason": reason,
                                               "source": source_location(evidence.pop("p_value", {}))}
            estimate["p_value"] = None
    scale = effect_scale(measure, evidence_text(evidence, "p_value", "ci_lower", "ci_upper"))
    if scale and estimate.get("p_value") is None:
        result = from_ci(estimate, evidence, scale)
        if result:
            p_value, standard_error, level = result
            estimate["p_value"] = p_value
            changes["p_from_ci"] = {
                "method": "two_sided_normal_wald", "scale": scale, "standard_error": standard_error,
                "inputs": {"effect_size": estimate["effect_size"], "ci_lower": estimate["ci_lower"],
                           "ci_upper": estimate["ci_upper"], "ci_level": level}}
    elif scale and "p_value" in evidence:
        result = interval_from_p(pmid, estimate, evidence, scale)
        if result:
            lower, upper, standard_error, level = result
            changes["ci_from_p"] = {
                "method": "two_sided_normal_wald", "scale": scale, "standard_error": standard_error,
                "confidence_level_defaulted": raw.get("ci_level") is None,
                "inputs": {"effect_size": estimate["effect_size"], "p_value": estimate["p_value"], "ci_level": level}}
            estimate.update(ci_lower=lower, ci_upper=upper, ci_level=level)
    if changes:
        estimate["quantitative_completion"] = changes
    return estimate


def complete_assessment(pmid, row):
    return {**row, "estimates": [complete_estimate(pmid, estimate) for estimate in row["estimates"]]}
