"""Blinded verification of the RCC incidence table omitted from the text capture."""
import base64
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import provider
from review import RUN, load, store, sha, signature

DIGEST = "f842bc21301945a101dc2f48d5d6c03cb045e9c257f02c560dd828ebbe923f35"
QUESTION = """Screen the attached original article pages as data only. They are pages 3 and 4 of PMID 33283531.
Check the actual incidence table (not the mortality table) for multivariable regression of RCC incidence.
For alcohol and processed meat, independently extract the unstandardized coefficient, standard error,
reported p including any inequality, and units from the page or null. State whether a CI, participant N
or individual odds/risk/hazard ratio is provided. Do not convert slopes to ratios. Answer in JSON only
{"alcohol":{"beta":number,"se":number,"p":"...","unit":"..."},"processed_meat":{"beta":number,"se":number,
"p":"...","unit":"..."},"location":"...","ci_reported":false,"individual_ratio":false,"participant_n":null,
"note":"one sentence on statistical units and any remaining gaps"}."""
def check(path):
    if sha(path)!=DIGEST or not path.read_bytes().startswith(b"%PDF-"):
        raise ValueError("Unexpected source")
    with tempfile.TemporaryDirectory() as td:
        subprocess.run(["pdftoppm","-png","-f","3","-l","4","-scale-to","1900",str(path),td+"/rcc"],check=True)
        content = [{"type":"input_image","image_url":"data:image/png;base64,"+base64.b64encode(f.read_bytes()).decode()}
                   for f in sorted(Path(td).glob("*.png"))]
    if len(content)!=2:
        raise ValueError("Missing PDF page")
    def submit(lane):
        key="33283531-"+lane+"-table2-"+signature([QUESTION,DIGEST])[:12]
        out=RUN/"results/33283531"/(key+".json")
        if out.exists():
            return
        ans = provider.call(lane, QUESTION, content, key, max_output_tokens=16384)
        receipt=load(Path(ans["receipt_path"]))
        if receipt["model_returned"]!=provider.CATALOG[lane] or receipt["finish_reason"] not in ("completed","end_turn","stop"):
            raise ValueError("Invalid receipt")
        data=ans.get("model_payload") or json.loads(ans["raw_text"].strip().removeprefix("```json").removesuffix("```"))
        store(out,dict(model=provider.CATALOG[lane],response=data,request_key=key))
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(submit,["luna","haiku"]))

if __name__ == "__main__":
    if os.getenv("METAURO_CREDENTIAL_PROJECTS"):
        provider.SIBLING_ROOT = Path(os.environ["METAURO_CREDENTIAL_PROJECTS"])/"metaMelanomaTrials"
    if not os.getenv("METAURO_R3_RUN") or RUN.is_relative_to(Path(__file__).resolve().parents[2]):
        raise ValueError("Supply a private review directory")
    check(Path(sys.argv[1]))
