"""Register a batch of manual, searchable article PDFs in a working R3 run."""
import argparse
from datetime import date
from pathlib import Path
import re
import shutil
import subprocess

from review import load, sha, store


def normalize(value):
    return re.sub("[^a-z0-9]", "", value.casefold())

def register(run, batch, expected, checked_on):
    batch.mkdir(parents=True, exist_ok=True)
    records = {r["pmid"]: r for r in load(run/"cohort.json")["records"]}
    checks = load(run/"retrieval_checks.json")
    source_index = {}
    for file in sorted(run.parent.glob("*.pdf")):
        if file.is_symlink():
            raise ValueError(f"Cannot register a linked source: {file.name}")
        first = subprocess.check_output(["pdftotext","-raw","-f","1","-l","2",str(file),"-"]).decode()
        heading = normalize(first)
        matches = [p for p in expected if normalize(records[p]["title"].split(". ")[0])[:39] in heading
                   and normalize(records[p]["first_author_surname"]) in heading]
        if len(matches) != 1 or matches[0] in source_index:
            raise ValueError(f"Ambiguous manual PDF: {file.name}, {matches}")
        pmid = matches[0]
        pages = subprocess.check_output(["pdftotext","-raw",str(file),"-"]).decode().rstrip("\f").split("\f")
        if not any(page.strip() for page in pages):
            raise ValueError(f"The source requires manual inspection for image-only text: {file.name}")
        supp = re.search(r"(?:supplementary|supplemental)\s+(?:material|tables?|data|file|appendix)|supporting\s+information|online\s+(?:appendix|supplement)", "\n".join(pages), re.I)
        if supp:
            raise ValueError(f"Supplement declaration requires inspection: {file.name}")
        source_index[pmid] = {"filename":file.name,"sha256":sha(file),"pages":len(pages),
            "selectable_characters_by_page":[len(page.strip()) for page in pages]}
    if set(source_index) != expected:
        raise ValueError(f"Missing manual sources for {sorted(expected - set(source_index))}")
    if (batch/"source_index.json").exists() and load(batch/"source_index.json") != source_index:
        raise ValueError("A different source inventory already exists in this batch directory")
    if not (batch/"receipts_before.json").exists():
        store(batch/"receipts_before.json",sorted(p.name for p in (run/"receipts").glob("*.json")))
    store(batch/"source_index.json",source_index)
    for pmid, entry in source_index.items():
        folder = run/"articles"/pmid
        if (run/"results"/pmid/"paired.json").exists():
            continue
        manifest_path = folder/"manifest.json"
        manifest = load(manifest_path)
        if "English" not in checks["records"][pmid]["publication_languages"]:
            raise ValueError(f"Publication language requires review: {pmid}")
        if manifest["supplements"].get("files") or manifest["supplements"].get("discovered_links"):
            raise ValueError(f"Source has separately identified supplements: {pmid}")
        backup = batch/(pmid+"-previous-manifest.json")
        if not backup.is_file():
            store(backup,manifest)
        src = run.parent/entry["filename"]
        target = folder/"manual_fulltext.pdf"
        if target.exists() and sha(target) != entry["sha256"]:
            raise ValueError(f"Different target file: {target}")
        if not target.exists():
            shutil.copyfile(src,target)
        if sha(target) != entry["sha256"]:
            raise ValueError(f"Staged file checksum differs: {pmid}")
        rel = str(target.relative_to(run))
        manifest["article"] = {"kind":"pdf","status":"verified","retrieved_path":rel,"sha256":entry["sha256"],
            "pages":entry["pages"],"bytes":target.stat().st_size,"content_type":"application/pdf",
            "origin":"Manual publisher or licensed journal-archive download","identity":{"title_match":True,"author_match":True}}
        manifest["supplements"].update(status="none_declared", evidence="The full manuscript supplied no declaration of a separate supplement. The earlier publisher check identified no article-specific attachment.")
        if rel not in manifest["owned_local_files"]:
            manifest["owned_local_files"].append(rel)
        store(manifest_path,manifest)
        check = checks["records"][pmid]
        coverage = "on every page" if all(entry["selectable_characters_by_page"]) else "on part of the manuscript"
        check.update(full_text_format="machine_readable",format_evidence=f"The manually supplied {entry['pages']}-page journal PDF contains extractable article text {coverage}.",format_source=check["retrieval_url"],format_verified_on=checked_on.isoformat())
    store(run/"retrieval_checks.json",checks)
    print("Registered",len(source_index),"manual PDFs")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True, help="Working R3 directory. Its parent contains the manual PDFs.")
    parser.add_argument("--batch", type=Path, required=True, help="Directory for the intake index and status snapshots")
    parser.add_argument("--pmid", action="append", required=True, help="An expected member of the manual batch")
    parser.add_argument("--date", type=date.fromisoformat, default=date.today())
    args = parser.parse_args()
    register(args.run.resolve(), args.batch.resolve(), set(args.pmid), args.date)
