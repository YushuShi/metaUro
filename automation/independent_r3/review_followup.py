"""Run the Dec 15 PMID-specific follow-up without changing the complete-source default."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import os

import provider
from review import RUN, assess, compact_large_packet, instructions, load, sha, signature, store
from source_packet import parts

ROOT = Path(__file__).resolve().parents[2]
COVERAGE = {
    "20150635": "Main HTML with table captions. Numerical bodies of Tables I–V unavailable.",
    "23775870": "Main PDF. The journal's additional online supporting information is unavailable.",
    "33283531": "Main HTML. Supplementary File S1 is unavailable. Check whether tables are visible.",
    "11159145": "Full journal PDF. Extract the total alcohol contrast of at least 30 g/day versus nondrinkers in men from the adjusted model, and distinguish any female estimate and trend test.",
}
ALCOHOL = {
    "pmid":"11159145", "title":"Alcohol consumption and bladder cancer risk: results from The Netherlands Cohort Study.",
    "contexts":[{"scope":"metaPee","context_id":"11159145|Alcohol|Bladder cancer",
                 "exposure":"Alcohol","cancer":"Bladder cancer","outcome":"Incidence"}],
}
PDF_URL = "https://cris.maastrichtuniversity.nl/ws/portalfiles/portal/652917/guid-cd66c942-1670-48dd-a0ab-e29fea656800-ASSET1.0.pdf"

PDF_DIGEST = "ed83b5b4bd31b58eccea001ac458abeef9ae86e4220aa070fd50c66804439d13"

def run(pmid, source, preview=False):
    if pmid == ALCOHOL["pmid"]:
        article = ALCOHOL
        path = source
        url = PDF_URL
    else:
        cohort = load(ROOT/"updates/independent_r3/2026-12-06/cohort.json")["records"]
        article = next(a for a in cohort if a["pmid"] == pmid)
        manifest = load(source/"articles"/pmid/"manifest.json")
        entry = manifest["article"]
        path = source/entry["retrieved_path"]
        url = entry["url"]
        if (str(manifest["pmid"]) != pmid or entry["status"] != "verified" or sha(path) != entry["sha256"]
                or path.resolve().parent != (source/"articles"/pmid).resolve() or path.is_symlink()):
            raise ValueError("Unverified source for " + pmid)
    if path.is_symlink() or not path.is_file():
        raise ValueError("Expected a regular file")
    digest = sha(path)
    if pmid == ALCOHOL["pmid"] and digest != PDF_DIGEST:
        raise ValueError("Expected the verified Maastricht journal PDF")
    components = {"article": parts(path, "article")}
    compact_large_packet(components)
    contexts = article["contexts"]
    scope, = {c["scope"] for c in contexts}
    tasks = [{k:c.get(k) for k in ("context_id","exposure","cancer","outcome")} for c in contexts]
    header = dict(pmid=pmid, title=article["title"], components=["article"], contexts=tasks,
                  available_material=COVERAGE[pmid])
    content = [{"type":"input_text","text":json.dumps(header, ensure_ascii=False)},
               {"type":"input_text","text":"Component: article (file "+path.name+")"}, *components["article"]]
    prompt = instructions(scope) + """
This follow-up is explicitly authorized to screen the available main article even when ancillary material is missing.
Use only the supplied article. Do not infer numbers from unavailable tables or supplements.
In each result add a 'material_gaps' array of short strings naming specific fields and where missing material
could resolve them, distinguishing confirmed from uncertain. Use [] if none. Record a concise 'coverage_note'
on what could or could not be established. A hidden table body is not evidence for an estimate.
If the design is ecological, describe the unit of analysis. Do not turn country correlations, regression
coefficients, nutrient components or surrogates into individual intake risk ratios. Preserve matching evidence.
Where the exposure is total processed meat distinguish the combined measure from specific products.
For a case-cohort study, label subcohort person-years and case counts separately from analytic participant N.
"""
    sig = signature(dict(header=header, prompt=prompt, parts=signature(content),
                         models=provider.CATALOG, source_hashes=[digest]))
    out = RUN/"results"/pmid
    ledger = dict(pmid=pmid, contexts=tasks, scope=scope, source_sha256=digest, url=url,
                  material=COVERAGE[pmid], source_and_prompt_signature=sig,
                  prompt_sha256=signature(prompt), format=path.suffix,
                  text_chars=sum(len(t.get("text","")) for t in content),
                  visual_count=sum(t["type"]=="input_image" for t in content))
    print(pmid, ledger["text_chars"], "chars,", ledger["visual_count"], "visuals", flush=True)
    if preview:
        return
    store(out/"source.json", ledger)
    def evaluate(lane):
        return assess(lane, scope, 0, sig, out, pmid, [c["context_id"] for c in tasks],
                      ["article"], prompt, content, components)
    with ThreadPoolExecutor(max_workers=2) as pool:
        names = list(pool.map(evaluate, ("luna","haiku")))
    assert sha(path)==digest
    store(out/"paired.json",dict(ledger,results=names))
    print(pmid, "paired", flush=True)

if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source",type=Path)
    parser.add_argument("pmid",nargs="+",choices=list(COVERAGE))
    parser.add_argument("--preview",action="store_true")
    opt = parser.parse_args()
    if os.getenv("METAURO_CREDENTIAL_PROJECTS"):
        provider.SIBLING_ROOT = Path(os.environ["METAURO_CREDENTIAL_PROJECTS"])/"metaMelanomaTrials"
    if "METAURO_R3_RUN" not in os.environ or RUN.is_relative_to(ROOT):
        parser.error("Use a private run directory outside the release")
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = [pool.submit(run,p,opt.source,opt.preview) for p in opt.pmid]
        for job in jobs:
            job.result()
