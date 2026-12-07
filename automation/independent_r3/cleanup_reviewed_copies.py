"""Remove positively identified run downloads that arrived outside their original manifest."""
import fcntl
import re
from pathlib import Path

from review import RUN, load, sha, store


def browser_artifacts():
    recorded={}
    for name in ("browser_sweep.json","browser_fulltext_sweep.json","browser_manual_revisit.json","browser_archive_sweep.json","browser_pdf_sweep.json"):
        path=RUN/name
        if path.is_file():
            for pmid,entry in load(path).get("visits",{}).items():
                if entry.get("sha256"):
                    recorded.setdefault(pmid,set()).add((entry.get("capture_name","publisher_article.html"),entry["sha256"]))
    unlocked=RUN/"verified_tab_captures.json"
    if unlocked.is_file():
        for pmid,entry in load(unlocked).items():
            if entry.get("sha256") and entry.get("path") in {"publisher_unlocked.html","publisher_article.html"}:
                recorded.setdefault(pmid,set()).add((entry["path"],entry["sha256"]))
    for receipt in (RUN/"articles").glob("*/additional_browser_capture_receipt.json"):
        info=load(receipt)
        if info.get("pmid")!=receipt.parent.name:
            continue
        for entry in info.get("files",[]):
            if entry.get("filename") in {"publisher_article.html","publisher_unlocked.html"}:
                recorded.setdefault(receipt.parent.name,set()).add((entry["filename"],entry["sha256"]))
    return recorded


def clean_viewer_resources(pmid, browser_destination):
    note = RUN / "deletion_receipts" / (pmid + "-browser-viewer-resources.json")
    if not note.exists():
        return 0
    receipt = load(note)
    if receipt.get("pmid") != pmid or receipt.get("status") != "retained_pending_pair_cleanup":
        return 0
    resources = RUN / receipt["companion_directory"]
    if resources.parent != browser_destination or resources.is_symlink() or not resources.name.endswith("_files"):
        return 0
    html = resources.with_name(resources.name[:-len("_files")] + ".html")
    entries = [(RUN / f["path"], f) for f in receipt["files"]]
    if not any(f == html for f, _ in entries):
        return 0
    for path, evidence in entries:
        if path != html and path.parent != resources:
            return 0
        if path.is_symlink() or (path.exists() and (not path.is_file() or
                path.stat().st_size != evidence["bytes"] or sha(path) != evidence["sha256"])):
            return 0
    count = sum(path.exists() for path, _ in entries)
    for path, _ in entries:
        path.unlink(missing_ok=True)
    if resources.is_dir() and not any(resources.iterdir()):
        resources.rmdir()
    receipt["status"] = "removed_after_paired_review"
    store(note, receipt)
    return count


def main():
    recorded=browser_artifacts()
    browser_destination=(RUN/"articles"/"582494").resolve()
    by_hash = {}
    for path in browser_destination.iterdir():
        if (path.is_symlink() or not path.is_file() or
                path.suffix.lower() not in {".pdf", ".doc", ".docx", ".xlsx", ".xls", ".zip", ".tif", ".tiff"}):
            continue
        by_hash.setdefault(sha(path), []).append(path)
    total=0
    for completed in (RUN/"results").glob("*/paired.json"):
        pmid=completed.parent.name
        directory=RUN/"articles"/pmid
        with (RUN/"locks"/(pmid+".lock")).open("a") as lock:
            try:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            pair=load(completed)
            if not pair.get("downloaded_components_deleted"):
                continue
            total += clean_viewer_resources(pmid, browser_destination)
            reviewed={f["sha256"] for f in pair["source_files"]}
            candidates=list(directory.glob("supplement_*"))+[directory/name for name,_ in recorded.get(pmid,())]
            for p in set(candidates):
                if not p.is_file() or p.is_symlink() or not p.resolve().is_relative_to(directory.resolve()) or p.suffix==".json":
                    continue
                digest=sha(p)
                from_browser=(p.name,digest) in recorded.get(pmid,set())
                exact_copy=digest in reviewed and re.fullmatch(r"supplement_\d+\.[A-Za-z0-9]+",p.name)
                if not from_browser and not exact_copy:
                    continue
                receipt={"filename":p.name,"sha256":digest,"bytes":p.stat().st_size,
                         "identity":"verified browser capture" if from_browser else "identical to a reviewed component"}
                existing=pair.setdefault("extra_download_cleanup",[])
                if receipt not in existing:
                    existing.append(receipt)
                    store(completed,pair)
                p.unlink()
                total+=1
            # Chrome can finish writes after its Save dialog and use the previous
            # run folder. Match the actual bytes to a completed review.
            for digest, p in ((h, f) for h in reviewed for f in by_hash.get(h, ())):
                if not p.is_file() or p.is_symlink() or sha(p)!=digest:
                    continue
                receipt={"filename":p.name,"run_relative_path":str(p.relative_to(RUN)),
                         "sha256":digest,"bytes":p.stat().st_size,
                         "identity":"Browser save in prior task folder matched the reviewed component by SHA-256"}
                extra=pair.setdefault("extra_download_cleanup",[])
                if receipt not in extra:
                    extra.append(receipt)
                    store(completed,pair)
                p.unlink()
                total+=1
    print("Additional verified run copies removed",total)

if __name__=="__main__":
    main()
