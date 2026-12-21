"""R3 review routing must leave scientific decisions and unrelated questions alone."""
import csv
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "automation/independent_r3"))
from apply_adjudication import build as adjudicate
from review_policy import crosses_fair, keep_question, monthly_disputes
from review_queue import BATCH, ORIGINAL, PAIRS, build, sha


@pytest.mark.parametrize("a,b,expected", [
    ("Fair", "Moderate", True), ("good", " FAIR ", True),
    ("Fair", "Fair", False), ("Moderate", "Good", False), ("Good", "Good", False),
    ("Fair", None, False), ("Good", None, False), (None, None, False),
])
def test_only_r3_threshold_splits_require_jbi(a, b, expected):
    assert crosses_fair(a, b) == crosses_fair(b, a) == expected
    left, right = {"jbi": {"grade": a}, "r2_jbi_grade": "Fair"}, {"jbi": {"grade": b}, "r2_jbi_grade": "Good"}
    for label in ("JBI grade", "JBI score", "Round 2 JBI grade", "Round 3 JBI grade",
                  "Case-control JBI item 10", "Composite endpoint, Cohort JBI item 1"):
        assert keep_question(label, left, right) is expected
    for label in ("Eligibility", "P value", "Case count", "Point estimate", "Study population"):
        assert keep_question(label, left, right)


def test_monthly_gate_keeps_non_jbi_disputes_and_separate_manual_holds():
    def claim(grade, stage="R3"):
        return {"stage": stage, "jbi": {"grade": grade}}
    fields = ["jbi.grade", "jbi.score_percent", "jbi.answers"]
    pair = {"context_id": "1", "comparison": "PRIMARY_VALIDATION", "different_fields": fields,
            "primary": claim("Moderate"), "validation": claim("Good")}
    sequential = {"context_id": "1", "comparison": "R2_R3", "different_fields": ["jbi.answers.q1"]}
    holds = ["eligibility", "extraction.effect_size", "human_review_required"]
    mixed = {**pair, "different_fields": fields + holds}
    split = {**pair, "validation": claim("Fair")}
    r2 = {**pair, "validation": claim("Fair", "R2")}
    rows = [pair, sequential, mixed, split, r2]
    assert list(monthly_disputes(rows, {"1"})) == [{**mixed, "different_fields": holds}, split, r2]
    assert list(monthly_disputes([sequential], set())) == [sequential]
    assert mixed["different_fields"] == fields + holds


def test_queue_matches_replayed_decisions_and_preserves_non_jbi_rows(tmp_path):
    report = build(tmp_path)
    assert report == json.loads((BATCH / "manifest.json").read_bytes())
    for name, digest in report["files"].items():
        assert sha(BATCH / name) == digest
    with (BATCH / "review_status.csv").open(encoding="utf-8-sig") as stream:
        status = {row["context_id"]: row for row in csv.DictReader(stream)}
    with (BATCH / "fields_for_human_review.csv").open(encoding="utf-8-sig") as stream:
        queue = list(csv.DictReader(stream))
    with (BATCH / "jbi_for_human_review.csv").open(encoding="utf-8-sig") as stream:
        focused = list(csv.DictReader(stream))
    assert len(focused) == 63 and len({row["PMID"] for row in focused}) == 34
    assert {(row["PMID"], row["Exposure"], row["Disease"]) for row in focused} == {
        (r["pmid"], r["exposure"], r["cancer"]) for r in status.values() if r["jbi_review_pending"] == "true"}
    kept = {int(row["Source row or context"]): row for row in queue if row["Batch"] == ORIGINAL.name}
    with (ORIGINAL / "fields_for_human_review.csv").open(encoding="utf-8-sig") as stream:
        for i, row in enumerate(csv.DictReader(stream), 2):
            if i in kept:
                assert row.items() <= kept[i].items()
            else:
                assert "JBI" in row["Luna's result"].split(" — ")[0]
    output = tmp_path / "replayed.jsonl"
    adjudicate(PAIRS / "paired_extractions.jsonl", ORIGINAL / "adjudicated_fields.csv",
               ORIGINAL / "fields_for_human_review.csv", output, tmp_path / "cleanup.csv")
    with (tmp_path / "cleanup.csv").open(encoding="utf-8-sig") as stream:
        cleanup = list(csv.DictReader(stream))
    assert len(cleanup) == 844
    assert all(r.items() <= status[r["context_id"]].items() for r in cleanup)
    old = (ORIGINAL / "adjudicated_extractions.jsonl").read_bytes().splitlines()
    for a, b in zip(old, output.read_bytes().splitlines(), strict=True):
        before, after = json.loads(a), json.loads(b)
        selected = [i for i in before.pop("human_review_rows") if i in kept]
        assert after.pop("human_review_rows") == selected
        assert before == after
        assert status[before["context_id"]]["human_review_pending"] == str(bool(selected)).lower()
    for row in status.values():
        split = {row["luna_jbi"], row["haiku_jbi"]} in ({"Fair", "Moderate"}, {"Fair", "Good"})
        assert (row["jbi_review_pending"] == "true") == split
    assert report["fields"] == {"original_requests": 9405, "jbi_closed": 1511, "jbi_pending": 124,
                                "other_pending": 7770}


@pytest.mark.parametrize("scope", ["MetaVir", "metaPee"])
def test_isolated_monthly_worker_filters_before_adjudication(tmp_path, scope):
    import shutil
    import subprocess

    root = Path(__file__).resolve().parents[1]
    worker = tmp_path / "automation"
    worker.mkdir()
    for name in ("__init__", "monthly_profile", "monthly_parallel", "monthly_adjudication", "monthly_review_csv"):
        shutil.copy(root / "runtime_code/monthly" / scope / "automation" / f"{name}.py", worker)
    shutil.copy(root / "automation/autonomous_scope.py", worker)
    shutil.copy(root / "automation/independent_r3/review_policy.py", worker)
    run = tmp_path / "data/monthly_updates/2026-12-01_2026-12-02"
    (run / "monthly_parallel").mkdir(parents=True)
    ids = [f"{i}|Coffee|Cancer" for i in range(1, 4)]
    contexts = [{"context_id": cid, "exposure": "Coffee", "cancer": "Cancer"} for cid in ids]
    articles = [{"pmid": str(i), "title": "Test", "candidate_contexts": [item]}
                for i, item in enumerate(contexts, 1)]
    def save(name, item):
        (run / name).write_text(json.dumps(item))

    save("candidates.json", {"articles": articles})
    save("first_screen.json", {"results": [{**item, "decision": "PASS"} for item in contexts]})
    save("second_screen.json", {"results": [{**item, "jbi": {"grade": "Good"}} for item in contexts]})
    primary = {"stage": "R3", "eligibility": "INCLUDE", "jbi": {"grade": "Moderate"}}
    save("full_text_review.json", {"results": [{**item, **primary, "pmc_source_status": "complete"}
                                             for item in contexts]})
    save("monthly_parallel/gemini_r3_results.json", {"results": contexts})
    save("monthly_parallel_comparison.json", {"validation_status": "complete", "records": [
        {**item, "chatgpt": primary, "claude_gemini": {**primary, "jbi": {"grade": "Fair" if i == 3 else "Good"}},
         "different_fields": ["jbi.grade"] + (["extraction.cases"] if i == 2 else [])}
        for i, item in enumerate(contexts, 1)]})
    script = """
from pathlib import Path
import sys
from automation import autonomous_scope, monthly_adjudication
autonomous_scope.configure_native_runtime()
autonomous_scope.configure_r3_review()
result = monthly_adjudication.adjudicate_run(Path(sys.argv[1]), Path(sys.argv[2]), execute=False)
print(result["csv_path"])
"""
    result = subprocess.run([sys.executable, "-c", script, str(run), str(tmp_path / "data/monthly_reports")],
                            cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    with Path(result.stdout.strip()).open(encoding="utf-8-sig") as stream:
        records = list(csv.DictReader(stream))
    assert [(row["context_id"], row["disagreement_fields"]) for row in records] == [
        (ids[1], "extraction.cases"), (ids[2], "jbi.grade")]
