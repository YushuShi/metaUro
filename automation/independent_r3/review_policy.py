"""Use only the independent full-text grades to decide which JBI questions remain open."""
import re


def grade(assessment):
    return (assessment.get("jbi") or {}).get("grade")


def crosses_fair(left, right):
    grades = {str(g).strip().casefold() for g in (left, right)}
    return "fair" in grades and bool(grades & {"moderate", "good"})


def jbi_question(label):
    # Match the field label, never the answer or a note mentioning quality.
    return bool(re.search(r"\bJBI (?:grade|score|item \d+)$", label, re.IGNORECASE))


def keep_question(label, luna, haiku):
    return not jbi_question(label) or crosses_fair(grade(luna), grade(haiku))


def monthly_disputes(disputes, full_text_ids):
    """Filter only JBI fields from paired R3 reviews before building the monthly gate.

    The independent comparison covers JBI for these pairs. An earlier R2
    disagreement must not trigger a second request about the same appraisal.
    """
    for row in disputes:
        primary, validation = row.get("primary", {}), row.get("validation", {})
        paired = (row["comparison"] == "PRIMARY_VALIDATION"
                  and primary.get("stage") == validation.get("stage") == "R3")
        sequential = row["comparison"] == "R2_R3" and row["context_id"] in full_text_ids
        if sequential or (paired and not crosses_fair(grade(primary), grade(validation))):
            fields = [f for f in row["different_fields"] if f != "jbi" and not f.startswith("jbi.")]
            if not fields:
                continue
            row = {**row, "different_fields": fields}
        yield row
