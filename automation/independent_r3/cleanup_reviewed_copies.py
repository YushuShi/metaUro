"""Remove verified R3 downloads only after all of an article's adjudications are closed."""
import argparse
import csv
from contextlib import nullcontext
import fcntl
import os
from pathlib import Path
import re

from assemble_extractions import verified_pair
from review import load, sha, store


def statuses(path):
    required = {"pmid", "context_id", "source_manifest_sha256", "human_review_pending"}
    grouped = {}
    if path.is_symlink():
        raise ValueError("Expected a regular adjudication status file")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        fields = reader.fieldnames or []
        if not required.issubset(fields) or len(set(fields)) != len(fields):
            raise ValueError("Invalid adjudication status columns")
        for row in reader:
            pmid, cid = row["pmid"], row["context_id"]
            checks = grouped.setdefault(pmid, {})
            if (not re.fullmatch(r"[0-9]+", pmid or "") or not cid or cid in checks or
                    row["human_review_pending"] not in {"true", "false"}):
                raise ValueError(f"Invalid or duplicate adjudication status at line {reader.line_num}")
            checks[cid] = row
    return grouped


def regular(path):
    """Reject links, including linked ancestors and paths outside the expected directory."""
    if path.resolve() != path or path.is_symlink():
        raise ValueError(f"Unsafe path: {path}")
    if not path.exists():
        return False
    if not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError(f"Expected a regular file without hard links: {path}")
    return True


def downloads(run, pmid, pair):
    directory = run / "articles" / pmid
    files = {}
    for entry in pair["source_files"]:
        name = Path(entry["filename"])
        if (name.is_absolute() or ".." in name.parts or name.suffix.lower() == ".json"
                or not re.fullmatch(r"[a-f0-9]{64}", entry["sha256"]) or directory / name in files):
            raise ValueError(f"Invalid download receipt for PMID {pmid}")
        files[directory / name] = entry["sha256"]
    # A second verified table-page copy can exist outside the article folder.
    qa = run / "results" / pmid / "layout_verification" / "pending_visual_source.pdf"
    files[qa] = next(f["sha256"] for f in pair["source_files"] if f["component"] == "article")
    # Browser saves can finish after pairing. Only consider this article's own
    # folder. Identical bytes elsewhere may still be needed for another article.
    reviewed = set(files.values())
    for path in directory.iterdir():
        if (path not in files and path.suffix.lower() != ".json" and
                re.fullmatch(r"supplement_\d+\.[A-Za-z0-9]+|publisher_(article|unlocked)\.html", path.name)
                and regular(path) and (digest := sha(path)) in reviewed):
            files[path] = digest
    # Check the whole set before removing any component.
    present = {}
    for path, digest in files.items():
        if regular(path):
            if sha(path) != digest:
                raise ValueError(f"Downloaded component changed after review: {path}")
            present[path] = digest
    return present


def cleanup(run, status, apply=False):
    if run.is_symlink():
        raise ValueError("Run directory must not be a link")
    run = run.resolve(strict=True)
    status_hash = sha(status)
    grouped = statuses(status)
    cohort = run / "cohort.json"
    regular(cohort)
    articles = load(cohort)["records"]
    if len({a["pmid"] for a in articles}) != len(articles):
        raise ValueError("Duplicate cohort PMID")
    total = 0
    for article in articles:
        pmid = article["pmid"]
        rows = grouped.get(pmid)
        if not rows or any(row["human_review_pending"] != "false" for row in rows.values()):
            continue
        completed = run / "results" / pmid / "paired.json"
        if not regular(completed):
            continue
        lock_path = run / "locks" / (pmid + ".lock")
        regular(lock_path)
        if apply:
            lock_path.parent.mkdir(exist_ok=True)
        with lock_path.open("a") if apply else nullcontext() as lock:
            if apply:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            regular(run / "articles" / pmid / "manifest.json")
            pair, _, reviews = verified_pair(run, article)
            if (rows.keys() != reviews["luna"].keys() or
                    any(row["source_manifest_sha256"] != pair["source_manifest_sha256"] for row in rows.values())):
                raise ValueError(f"Incomplete or stale adjudication for PMID {pmid}")
            files = downloads(run, pmid, pair)
            if not files:
                continue
            print(pmid, len(files), "verified download(s)")
            if apply:
                if sha(status) != status_hash:
                    raise ValueError("Adjudication status changed during cleanup")
                for path, digest in files.items():
                    if not regular(path) or sha(path) != digest:
                        raise ValueError(f"Download changed during cleanup: {path}")
                    path.unlink()
                pair["downloaded_components_deleted"] = True
                pair.setdefault("adjudicated_cleanup", []).append({
                    "status_sha256": status_hash,
                    "files": [{"filename": str(p.relative_to(run)), "sha256": h} for p, h in files.items()]})
                store(completed, pair)
            total += len(files)
    return total


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, default=os.getenv("METAURO_R3_RUN"),
                        required=not os.getenv("METAURO_R3_RUN"))
    parser.add_argument("--status", type=Path, required=True, help="Adjudicated comparison status CSV")
    parser.add_argument("--apply", action="store_true", help="Remove verified downloads after validation")
    args = parser.parse_args()
    total = cleanup(args.run, args.status, args.apply)
    print("Removed" if args.apply else "Would remove", total, "download(s)")


if __name__ == "__main__":
    main()
