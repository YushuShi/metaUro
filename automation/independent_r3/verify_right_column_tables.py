"""Recheck table-page images for papers with a verified source layout correction."""
from concurrent.futures import ThreadPoolExecutor
import fcntl
import hashlib
import shutil
from urllib.request import Request,urlopen

from review import RUN,load,process,sha,store


PAGES={"18159981":[2],"20192575":[2],"20843123":[2],"21627352":[3],"3368406":[7,8,9,10]}


def verify(article):
    pmid=article["pmid"]
    pages=PAGES[pmid]
    directory=RUN/"articles"/pmid
    output=RUN/"results"/pmid
    audit=output/"layout_verification"/"completed.json"
    with (RUN/"locks"/(pmid+".lock")).open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        if audit.exists():return
        manifest=load(directory/"manifest.json")
        entry=manifest["article"]
        source=RUN/entry["retrieved_path"]
        retained=audit.parent/"pending_visual_source.pdf"
        if retained.is_file():
            if sha(retained)!=entry["sha256"]:raise ValueError("Retained source hash mismatch")
            if not source.exists():
                shutil.copyfile(retained,source)
        if not source.exists():
            receipt=load(directory/"pdf_recovery.json")["verified_pdf"]
            if receipt["sha256"]!=entry["sha256"]:raise ValueError("Conflicting publisher hashes")
            with urlopen(Request(receipt["source_url"],headers={"User-Agent":"metaUro R3 article verification/1.0"}),timeout=35) as r:
                data=r.read(30_000_001)
            if hashlib.sha256(data).hexdigest()!=entry["sha256"]:raise ValueError("Returned source changed")
            source.write_bytes(data)
        if sha(source)!=entry["sha256"]:raise ValueError("Local source changed")
        prior=load(output/"paired.json")["results"] if (output/"paired.json").is_file() else []
        process(article,additional_visual_pages=pages)
        pair=load(output/"paired.json")
        for name in pair["results"]:
            result=load(output/name)
            signature=result["source_and_prompt_signature"]
            ledgers=[p for p in output.glob("inputs-*-"+signature[:12]+".json")]
            if len(ledgers)!=1 or not set(pages)<=set(load(ledgers[0]).get("rendered_pdf_pages",{}).get("article",[])):
                raise ValueError("Rendered-page receipt is missing")
            if pmid=="3368406" and dict(load(ledgers[0]).get("rendered_full_page_rotations_clockwise",{}).get("article",[])) != {p:90 for p in pages}:
                raise ValueError("The corrected upright pages are missing from the signed input")
        if retained.exists():
            if sha(retained)!=entry["sha256"]:raise ValueError("QA copy changed during review")
            retained.unlink()
        store(audit,{"pmid":pmid,"source_sha256":entry["sha256"],"additional_table_pages":pages,
                     "earlier_results":prior,"verified_results":pair["results"],"source_files_cleaned":pair["downloaded_components_deleted"]})
        print(pmid,"table-page check and source cleanup complete",flush=True)


if __name__=="__main__":
    articles=[a for a in load(RUN/"cohort.json")["records"] if a["pmid"] in PAGES]
    with ThreadPoolExecutor(3) as pool:
        list(pool.map(verify,articles))
