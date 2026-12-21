"""Exercise private R3 runs without network calls or real downloads."""
import csv
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "automation/independent_r3"))
import review
from assemble_extractions import MODELS
from cleanup_reviewed_copies import cleanup
from export_review_overlay import export, read_csv, save_csv
from review import load, sha, store


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setattr(review, "RUN", tmp_path)
    article = {"pmid": "123", "title": "Example", "contexts": [
        {"scope": "metaPee", "context_id": cid, "r2_baseline_by_track": {}}
        for cid in ("123|Tea|Bladder", "123|Coffee|Bladder")]}
    store(tmp_path / "cohort.json", {"records": [article]})
    directory = tmp_path / "articles/123"
    directory.mkdir(parents=True)
    source = directory / "article.pdf"
    source.write_bytes(b"test main article")
    supplement = directory / "supplement_1.pdf"
    supplement.write_bytes(b"test supplement")
    manifest = directory / "manifest.json"
    store(manifest, {"pmid": "123", "article": {"status": "verified", "sha256": sha(source),
                    "retrieved_path": source.name}, "supplements": {"status": "complete",
                    "files": [{"retrieved_path": supplement.name, "sha256": sha(supplement)}]}})

    def assess(reviewer, scope, start, sig, out, pmid, ids, *args):
        name = reviewer + "-review.json"
        rows = [{"context_id": cid, "decision": "INCLUDE", "estimates": []} for cid in ids]
        store(out / name, {"pmid": pmid, "reviewer": reviewer, "model": MODELS[reviewer],
                           "assessment": {"pmid": pmid, "results": rows}})
        return name

    monkeypatch.setitem(sys.modules, "provider", SimpleNamespace(CATALOG=MODELS))
    monkeypatch.setitem(sys.modules, "source_packet", SimpleNamespace(parts=lambda *args: []))
    monkeypatch.setattr(review, "instructions", lambda scope: "mock")
    monkeypatch.setattr(review, "assess", assess)
    assert review.process(article) == "paired"
    assert review.process(article) == "previously reviewed"
    pair = tmp_path / "results/123/paired.json"
    assert not load(pair)["downloaded_components_deleted"]
    assert source.exists() and supplement.exists()
    rows = [{"pmid": "123", "context_id": c["context_id"], "source_manifest_sha256": sha(manifest),
             "human_review_pending": "false"} for c in article["contexts"]]
    status = tmp_path / "status.csv"
    save_csv(status, list(rows[0]), rows)
    return SimpleNamespace(root=tmp_path, status=status, source=source, supplement=supplement,
                           pair=pair, manifest=manifest, rows=rows)


def test_export_before_cleanup(run):
    root = run.root
    store(root / "run_summary.json", {"paired_articles": 1, "paired_contexts": 2, "cohort_articles": 1,
          "cohort_contexts": 2, "quantitative_completion": {}, "cost_by_model": {}})
    store(root / "receipts/r.json", {"request_key": "r", "model_requested": MODELS["luna"]})
    store(root / "provenance.json", {"inputs": {"pinned_V2_commit": "test"}, "selection": {}})
    store(root / "baseline_r3_coverage.json", {})
    (root / "comparison_summary.txt").write_text("test")
    save_csv(root / "field_comparison.csv", ["pmid", "context_id"], run.rows)
    status = {"pmid": "123", "paired_review_status": "paired", "source_files_deleted": False}
    save_csv(root / "article_status.csv", list(status), [status])
    assert export(root, root / "export")["paired_contexts"] == 2
    assert read_csv(root / "export/article_status.csv")[0]["source_files_deleted"] == "False"
    assert run.source.exists() and run.supplement.exists()
    run.manifest.write_text(run.manifest.read_text() + " ")
    with pytest.raises(ValueError, match="identity mismatch"):
        export(root, root / "export")


@pytest.mark.parametrize("case", ["pending", "empty", "not_paired"])
def test_keep_if_any_context_open_or_no_decision(run, case):
    if case == "pending":
        run.rows[1]["human_review_pending"] = "true"
    if case == "not_paired":
        run.pair.unlink()
    save_csv(run.status, list(run.rows[0]), [] if case == "empty" else run.rows)
    assert cleanup(run.root, run.status, apply=True) == 0
    assert run.source.exists() and run.supplement.exists()


@pytest.mark.parametrize("case", ["missing", "extra", "duplicate", "unknown", "wrong_hash",
                                  "wrong_pair", "incomplete_lane", "changed_file", "symlink",
                                  "linked_directory", "hardlink", "traversal"])
def test_reject_unsafe_or_inconsistent_cleanup_before_removing_any_component(run, case):
    pair = load(run.pair)
    if case == "missing":
        run.rows.pop()
    elif case == "extra":
        run.rows.append({**run.rows[0], "context_id": "123|Other|Bladder"})
    elif case == "duplicate":
        run.rows.append(run.rows[0])
    elif case == "unknown":
        run.rows[0]["human_review_pending"] = ""
    elif case == "wrong_hash":
        run.rows[0]["source_manifest_sha256"] = "a" * 64
    elif case == "wrong_pair":
        pair["pmid"] = "456"
    elif case == "incomplete_lane":
        pair["results"].pop()
    elif case == "changed_file":
        run.supplement.write_bytes(b"new source")
    elif case == "symlink":
        original = run.supplement.rename(run.root / "other.pdf")
        run.supplement.symlink_to(original)
    elif case == "linked_directory":
        original = run.source.parent.rename(run.root / "elsewhere")
        run.source.parent.symlink_to(original, target_is_directory=True)
    elif case == "hardlink":
        (run.root / "other.pdf").hardlink_to(run.supplement)
    elif case == "traversal":
        pair["source_files"][1]["filename"] = "../123/supplement_1.pdf"
    store(run.pair, pair)
    save_csv(run.status, list(run.rows[0]), run.rows)
    with pytest.raises(ValueError):
        cleanup(run.root, run.status, apply=True)
    assert run.source.exists() and run.supplement.exists()
    assert not load(run.pair)["downloaded_components_deleted"]


def test_cleanup_requires_apply_and_preserves_receipts_and_unrelated_files(run):
    other = run.source.parent / "supplement_2.pdf"
    other.write_bytes(b"unreviewed")
    duplicate = run.source.parent / "supplement_3.pdf"
    duplicate.write_bytes(run.supplement.read_bytes())
    qa = run.pair.parent / "layout_verification/pending_visual_source.pdf"
    qa.parent.mkdir()
    qa.write_bytes(run.source.read_bytes())
    assert cleanup(run.root, run.status) == 4
    files = (run.source, run.supplement, qa, duplicate)
    assert all(p.exists() for p in files)
    assert cleanup(run.root, run.status, apply=True) == 4
    assert not any(p.exists() for p in files)
    assert other.exists() and run.manifest.exists()
    pair = load(run.pair)
    assert pair["downloaded_components_deleted"]
    assert pair["adjudicated_cleanup"][0]["status_sha256"] == sha(run.status)
    assert cleanup(run.root, run.status, apply=True) == 0
