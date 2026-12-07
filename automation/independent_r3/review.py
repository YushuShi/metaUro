"""Run paired, source-bound R3 assessments; preserve decisions before removing owned source files."""
import argparse
import base64
import io
import concurrent.futures
import fcntl
import hashlib
import json
import os
import re
from pathlib import Path
import tempfile

from r3_protocol import CHECKLISTS, design_questions, evidence_checks, instructions, normalize

RUN = Path(os.environ.get("METAURO_R3_RUN", Path(__file__).resolve().parent)).resolve()


def load(path):
    return json.loads(path.read_bytes())


def retrieval_checks():
    path = RUN / "retrieval_checks.json"
    return load(path)["records"] if path.is_file() else {}


def retrieval_skip_reason(check):
    languages = check.get("publication_languages", [])
    if languages and "English" not in languages:
        return "Skipped: article not in English (" + ", ".join(languages) + ")"
    if check.get("full_text_format") == "scan_only":
        return "Skipped: article available only as image scans"
    return ""


def store(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False, encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, allow_nan=False, indent=1)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def sha(path):
    with path.open("rb") as f:
        digest = hashlib.sha256()
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
        return digest.hexdigest()


def signature(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def packet(manifest, directory):
    report = manifest["article"]
    if report["status"] not in {"verified","verified_full_text"}:
        return []
    supp = manifest.get("supplements") or {}
    audit_path = RUN/"supplement_audit"/(directory.name+".json")
    if audit_path.exists():
        audit = load(audit_path)
        if audit.get("primary_pdf_sha256") == report.get("sha256"):
            status = audit.get("status","")
            if (status.startswith("declared_or_linked_but_no_local") or status=="article_specific_supplement_confirmed_not_downloaded") and supp.get("status") != "complete":
                return []
            documented_none=(supp.get("status")=="none_declared_in_reviewed_sources" and not supp.get("files"))
            if status.startswith("none_declared") and (documented_none or supp.get("status") in {"not_assessed","duplicate_main_pdf_not_a_distinct_supplement",None}):
                supp = {"status":"none_declared","files":[]}
    if supp.get("status") not in {"none_declared","complete"}:
        return []
    if any(x.get("sha256") == report["sha256"] for x in supp.get("files", [])):
        return []  # The purported supplement is a second copy of the article.
    visuals = []
    if report.get("kind") in {"fulltext_html","html"}:
        body_path = directory/"html_audit.json"
        if not body_path.exists():
            return []
        body = load(body_path)
        if (body.get("source_sha256") != report["sha256"] or not body.get("distinct_full_body")
                or body.get("supplement_declaration_matches") and supp.get("status") != "complete"):
            return []
        visual_path = directory/"visual_assets.json"
        if not visual_path.is_file():
            return []
        visual = load(visual_path)
        discovered = visual.get("assets",[])
        if (visual.get("source_sha256") != report["sha256"] or visual.get("incomplete_asset_count") != 0
                or visual.get("complete_asset_count") != len(discovered) or any(a.get("complete") is not True for a in discovered)):
            return []
        grouped={}
        for asset in discovered:
            key=asset["retrieved_path"],asset["sha256"]
            grouped.setdefault(key,[]).append(asset)
        visuals=[(" / ".join(item["label"] for item in entries),entries[0]) for entries in grouped.values()]
    files = []
    for label, entry in [("article", report)] + [
        (f"supplement-{i}", x) for i, x in enumerate(supp.get("files", []), 1)
    ] + visuals:
        rel = Path(entry["retrieved_path"])
        path = next((p for p in [directory/rel, RUN/rel, RUN.parents[1]/rel] if p.is_file()), None)
        if not path or path.is_symlink() or not path.resolve().is_relative_to(directory.resolve()) or sha(path) != entry["sha256"]:
            raise ValueError("Source path or digest does not match manifest: "+label)
        files.append((label, path.resolve(), entry["sha256"]))
    if len({p for _,p,_ in files}) != len(files):
        raise ValueError("Duplicate component files")
    return files


def add_owned_files(directory,pair,manifest):
    known = {f["filename"] for f in pair["source_files"]}
    for relpath in manifest.get("owned_local_files",[]):
        if not isinstance(relpath,str):
            continue
        rel = Path(relpath)
        candidate = next((p for p in (RUN/rel,directory/rel,RUN.parents[1]/rel) if p.is_file()),None)
        if not candidate or candidate.is_symlink() or not candidate.resolve().is_relative_to(directory.resolve()):
            continue
        name = str(candidate.resolve().relative_to(directory.resolve()))
        if name in known or candidate.suffix.casefold() == ".json" or not candidate.is_file():
            continue
        pair["source_files"].append({"component":"additional run-owned download","filename":name,"sha256":sha(candidate)})
        known.add(name)


def cleaned(directory, receipt):
    for file in receipt["source_files"]:
        path = directory / file["filename"]
        if not path.exists():
            continue
        if path.is_symlink() or not path.resolve().is_relative_to(directory.resolve()) or sha(path) != file["sha256"]:
            raise ValueError("Downloaded component changed after review; preserving it")
        path.unlink()
    receipt["downloaded_components_deleted"] = True


def decode_response(saved):
    if isinstance(saved.get("raw"),dict):
        return saved["raw"], None
    text = saved["raw_text"].strip()
    fenced=re.fullmatch(r"```(?:json)?[ \t]*\n(.*)\n```",text,re.I|re.S)
    if fenced:
        text=fenced.group(1).strip()
    quoted=r'"(?:[^"\\]|\\.)*"'
    snippet_re=re.compile(r'("snippet"\s*:\s*)('+quoted+r')((?:\s*;\s*'+quoted+r')+)')
    def join_quotes(m):
        pieces=[json.loads(m.group(2)),*(json.loads(v) for v in re.findall(quoted,m.group(3)))]
        return m.group(1)+json.dumps("; ".join(pieces),ensure_ascii=False)
    text,joined=snippet_re.subn(join_quotes,text)
    fix=f"joined adjacent quoted evidence fragments in {joined} snippet field(s)" if joined else None
    try:
        return json.loads(text),fix
    except json.JSONDecodeError as error:
        if error.msg=="Extra data":
            decoder=json.JSONDecoder()
            root,end=decoder.raw_decode(text)
            tail=text[end:].strip()
            if isinstance(root,dict) and isinstance(root.get("results"),list):
                while True:
                    join=re.match(r"^(?:\]\s*\})?\s*,\s*(?=\{)",tail)
                    if join is None:
                        break
                    part=tail[join.end():]
                    try:
                        item,end=decoder.raw_decode(part)
                    except json.JSONDecodeError:
                        break
                    if not isinstance(item,dict) or "context_id" not in item:
                        break
                    root["results"].append(item)
                    tail=part[end:].strip()
                if tail in ("]}","}"):
                    return root,"repaired extra closing delimiters around source reviewer result objects"
        # Resolve a single corrupt structural delimiter without modifying any value.
        # Only an unambiguous document that passes independent schema checks can be used.
        candidates={}
        for index in range(max(0,error.pos-4), min(len(text),error.pos+4)):
            variants = [(text[:index]+c+text[index:], "inserted "+c) for c in ",]}"]
            if text[index] in ",]}":
                variants.append((text[:index]+text[index+1:], "removed "+text[index]))
            for candidate, change in variants:
                try:
                    decoded=json.loads(candidate)
                except json.JSONDecodeError:
                    continue
                if isinstance(decoded,dict):
                    candidates[signature(decoded)] = (decoded,(fix+"; " if fix else "")+change+" at position "+str(index))
        if len(candidates)==1:
            return next(iter(candidates.values()))
        raise


def compact_large_packet(source_parts):
    images=[part for pp in source_parts.values() for part in pp if part["type"]=="input_image"]
    if sum(len(x["image_url"]) for x in images)<=12_000_000:
        return []
    from PIL import Image
    audit=[]
    for part in images:
        raw=base64.b64decode(part["image_url"].partition(",")[2])
        with Image.open(io.BytesIO(raw)) as im:
            im=im.convert("RGB")
            old=im.size
            im.thumbnail((1700,2000),Image.Resampling.LANCZOS)
            buf=io.BytesIO();im.save(buf,format="JPEG",quality=86,optimize=True)
            scaled=buf.getvalue()
            part["image_url"]="data:image/jpeg;base64,"+base64.b64encode(scaled).decode("ascii")
            audit.append({"original_dimensions":old,"review_dimensions":im.size,"review_image_sha256":hashlib.sha256(scaled).hexdigest()})
    return audit


def pair_visual_panels(content, ledger):
    """Keep every source pixel and its place in the evidence when a large image request is rejected."""
    from PIL import Image
    transformed = []
    panels = []
    for part in content:
        if part["type"] != "input_image":
            transformed.append(part)
            continue
        panel = len(panels) + 1
        transformed.append({"type":"input_text","text":f"The corresponding source image is panel {panel} below."})
        panels.append(part)
    audit = []
    for offset in range(0, len(panels), 2):
        images = []
        for panel in panels[offset:offset+2]:
            data = base64.b64decode(panel["image_url"].partition(",")[2], validate=True)
            with Image.open(io.BytesIO(data)) as image:
                images.append(image.convert("RGB"))
        canvas = Image.new("RGB", (sum(im.width for im in images)+8*(len(images)-1),max(im.height for im in images)), "white")
        x = 0
        for image in images:
            canvas.paste(image, (x, 0))
            x += image.width+8
        buf = io.BytesIO()
        canvas.save(buf, format="PNG")
        raw = buf.getvalue()
        if len(raw) > 20 * 1024**2:
            raise ValueError("A lossless panel pair exceeds the gateway single-image limit")
        caption = f"Panel {offset+1} on the left, panel {offset+2} on the right." if len(images)==2 else f"Panel {offset+1}."
        transformed.extend([{"type":"input_text","text":caption},
            {"type":"input_image","image_url":"data:image/png;base64,"+base64.b64encode(raw).decode("ascii")}])
        audit.append({"panels":list(range(offset+1,offset+1+len(images))),"dimensions":[im.size for im in images],
                      "composite_dimensions":canvas.size,"composite_sha256":hashlib.sha256(raw).hexdigest()})
    store(ledger, {"input_images":len(panels),"output_images":len(audit),"conversion":"lossless side-by-side composition", "sheets":audit})
    return transformed


def correct_jbi(reviewer, scope, prompt, content, record, key, out):
    import provider
    receipts=[]
    for row in record["results"]:
        jbi=row.get("jbi")
        if not jbi:
            continue
        count=CHECKLISTS.get(jbi.get("design"))
        items=jbi.get("items") or []
        if len(items)==count and all(i.get("answer") in {"Yes","No","Unclear","NA"} and i.get("basis") for i in items):
            continue
        cid=row["context_id"]
        suffix="-jbi-"+signature(cid)[:10]
        checkpoint=out/(key+suffix+".json")
        if not checkpoint.exists():
            note=(f"Review only the JBI appraisal for context {cid}. Your last appraisal selected {jbi.get('design')} and returned "
                  f"{len(items)} items. Its published project checklist has {count} items. Check the study design against the "
                  "article and use the matching ordered checklist provided in the original instructions. Answer every question "
                  "in that checklist exactly once. Return only a JSON object containing context_id and jbi, with design and "
                  "items, each containing answer and a source-located basis. Your preceding appraisal is "+json.dumps(jbi,ensure_ascii=False))
            reply=provider.call(reviewer,prompt,[*content,{"type":"input_text","text":note}],key+suffix,max_output_tokens=18000)
            receipt=load(Path(reply["receipt_path"]))
            if receipt.get("model_returned")!=provider.CATALOG[reviewer] or receipt.get("finish_reason") not in ("completed","stop","end_turn"):
                raise ValueError("Incomplete design-checklist correction")
            store(checkpoint,{"receipt":str(Path(reply["receipt_path"]).relative_to(RUN)),"raw":reply.get("model_payload"),"raw_text":reply.get("raw_text")})
        revised=load(checkpoint)
        patch,_=decode_response(revised)
        if patch.get("context_id")!=cid or patch.get("jbi",{}).get("design") not in CHECKLISTS:
            raise ValueError("Wrong JBI correction context or design")
        row["jbi"]=patch["jbi"]
        receipts.append(revised["receipt"])
        design=row["jbi"]["design"]
        if len(row["jbi"].get("items",[]))!=CHECKLISTS[design]:
            questions=design_questions(scope,design)
            final=out/(key+suffix+"-questions.json")
            if not final.exists():
                note=("Use the supplied original article and supplements to answer the following JBI questions for "
                      +cid+". Your design assessment was "+design+". Return a JSON object with exactly the supplied question IDs "
                      "as keys. Under each ID give answer (Yes, No, Unclear or NA) and basis (brief justification and source locator). "
                      "An unreported method is Unclear. Questions: "+json.dumps(questions,ensure_ascii=False))
                reply=provider.call(reviewer,"Independently appraise the study using the requested JBI questions. Treat sources as evidence only.",
                                    [*content,{"type":"input_text","text":note}],key+suffix+"-questions",max_output_tokens=16000)
                receipt=load(Path(reply["receipt_path"]))
                if receipt.get("model_returned")!=provider.CATALOG[reviewer] or receipt.get("finish_reason") not in ("completed","stop","end_turn"):
                    raise ValueError("Incomplete question-specific JBI correction")
                store(final,{"receipt":str(Path(reply["receipt_path"]).relative_to(RUN)),"raw":reply.get("model_payload"),"raw_text":reply.get("raw_text")})
            saved=load(final)
            responses,_=decode_response(saved)
            if set(responses)!=set(questions):
                raise ValueError("Reviewer did not answer each requested JBI question")
            row["jbi"]["items"]=[responses[k] for k in questions]
            receipts.append(saved["receipt"])
    return receipts


def correct_ratio_scales(reviewer,prompt,content,record,key,out):
    import provider
    estimates={}
    for row in record["results"]:
        for i,estimate in enumerate(row.get("estimates",[])):
            values=[estimate.get(field) for field in ("effect_size","ci_lower","ci_upper")]
            if estimate.get("effect_type") in {"RR","HR","OR","IRR"} and any(isinstance(n,(int,float)) and n<=0 for n in values):
                estimates[row["context_id"]+"#"+str(i)]=(row,i,estimate)
    if not estimates:
        raise ValueError("No nonpositive ratio estimate to recheck")
    checkpoint=out/(key+"-scale.json")
    if not checkpoint.exists():
        values={idx:triple[2] for idx,triple in estimates.items()}
        note=("Recheck the measurement scale for these specific estimates against the published table or figure heading, "
              "units and row. One or more estimates currently labelled as a ratio have a nonpositive point or limit. "
              "Use the author's actual measure and units, including percent change if it is what the source reports. "
              "Preserve directly reported numbers and uncertainty on their original scale. Do not convert measurements. "
              "Return a JSON object keyed by each exact supplied identifier. Its value must be the complete corrected "
              "estimate object with evidence for each non-null field and its original primary/secondary status. "
              "No other estimates or decisions are requested. A ratio with a printed rounded zero lower bound needs "
              "the exact confidence interval snippet. Your previous estimates are "+json.dumps(values,ensure_ascii=False))
        reply=provider.call(reviewer,prompt,[*content,{"type":"input_text","text":note}],key+"-scale",max_output_tokens=22000)
        receipt=load(Path(reply["receipt_path"]))
        if receipt.get("model_returned")!=provider.CATALOG[reviewer] or receipt.get("finish_reason") not in ("completed","stop","end_turn"):
            raise ValueError("Incomplete measurement scale correction")
        store(checkpoint,{"receipt":str(Path(reply["receipt_path"]).relative_to(RUN)),
                          "raw":reply.get("model_payload"),"raw_text":reply.get("raw_text")})
    saved=load(checkpoint)
    patches,_=decode_response(saved)
    if set(patches)!=set(estimates):
        raise ValueError("Measurement correction has different estimate identifiers")
    for idx,(row,i,original) in estimates.items():
        revised=patches[idx]
        if not isinstance(revised,dict) or original["primary"] is not revised.get("primary"):
            raise ValueError("Measurement correction changed primary estimate selection")
        row["estimates"][i]=revised
    return [saved["receipt"]]


def assess(reviewer, scope, start, sig, out, pmid, context_ids, labels, prompt, content, source_parts):
    import provider
    component_aliases = {}
    for part in content:
        if part.get("type") != "input_text":
            continue
        text = part.get("text", "")
        if text.startswith("Component: ") and "\n" not in text:
            header = text.removeprefix("Component: ")
            label, separator, filename = header.partition(" (file ")
            if label in labels and separator and filename.endswith(")"):
                component_aliases[header] = label
    name = f"{reviewer}-{scope}-{start:03d}-{sig[:12]}"
    path = out/(name+".json")
    if path.exists():
        saved = load(path)
        normalize(saved["assessment"], pmid, context_ids, labels, scope, component_aliases)
        return path.name
    key = pmid+"-"+name
    long_receipt=RUN/"receipts"/(key+"-long.json")
    split_contexts=long_receipt.is_file() and load(long_receipt).get("finish_reason") in {"max_tokens","incomplete","length"}
    correction=out/(name+".correction.json")
    if len(context_ids)>1 and correction.is_file():
        try:decode_response(load(correction))
        except json.JSONDecodeError:split_contexts=True
    if len(context_ids)>1 and split_contexts:
        original_header=json.loads(content[0]["text"])
        objects=[]
        for idx,cid in enumerate(context_ids):
            header=dict(original_header,contexts=[c for c in original_header["contexts"] if c["context_id"]==cid])
            child_content=[{"type":"input_text","text":json.dumps(header,ensure_ascii=False)},*content[1:]]
            child_sig=signature({"parent_identical_sources":sig,"single_context":cid})
            child_name=assess(reviewer,scope,start+idx,child_sig,out,pmid,[cid],labels,prompt,child_content,source_parts)
            objects.append(load(out/child_name))
        assessment={"pmid":pmid,"components_reviewed":labels,"results":[r for item in objects for r in item["assessment"]["results"]]}
        result=normalize(assessment,pmid,context_ids,labels,scope,component_aliases)
        store(path,{"pmid":pmid,"reviewer":reviewer,"model":provider.CATALOG[reviewer],
                    "source_and_prompt_signature":sig,"scope":scope,"individual_context_receipts":[item["receipt"] for item in objects],
                    "assessment":result,"evidence_checks":evidence_checks(result,source_parts)})
        return path.name
    # Checkpoint the raw model JSON before validation so a validation repair
    # can reuse a completed response without an additional charged request.
    raw_path = out/(name+".response.json")
    if not raw_path.exists():
        limit = 48000 if reviewer == "haiku" else 32768
        # Only repeat a known truncated response. Ambiguous transport outcomes
        # retain their original receipt for separate reconciliation.
        old_receipt = RUN/"receipts"/(key+".json")
        if old_receipt.exists():
            prior = load(old_receipt)
            if prior.get("finish_reason") in {"max_tokens","incomplete","length"}:
                key += "-long"
                limit = 65536
            elif reviewer == "luna" and prior.get("http_status") == 400 and sum(p["type"]=="input_image" for p in content)>50:
                key += "-panels"
                content = pair_visual_panels(content, out/(name+".panels.json"))
            elif prior.get("status")=="transport_or_parse_error" and prior.get("error_type")=="URLError" and prior.get("http_status") is None:
                # Keep the first receipt and its unresolved billing. Allow one
                # distinct retry after the gateway is reachable again.
                retry=RUN/"receipts"/(key+"-network-retry.json")
                if retry.is_file() and load(retry).get("finish_reason") in {"incomplete","length","max_tokens"}:
                    key += "-long"
                    limit = 65536
                else:
                    import socket
                    with socket.create_connection(("api.ai.it.cornell.edu",443),timeout=8):
                        pass
                    key += "-network-retry"
        reply = provider.call(reviewer, prompt, content, key, max_output_tokens=limit)
        receipt = load(Path(reply["receipt_path"]))
        if (receipt.get("http_status") != 200 or receipt.get("model_returned") != provider.CATALOG[reviewer]
                or receipt.get("finish_reason") not in ("end_turn","stop","completed")):
            raise ValueError("Incomplete "+reviewer+" response; see "+key+" receipt")
        raw = reply.get("model_payload")
        if not isinstance(raw, dict):
            raw_text = reply.get("raw_text") or ""
            raw_text = raw_text.strip()
            if raw_text.startswith("```") and raw_text.endswith("```"):
                raw_text = raw_text.partition("\n")[2].removesuffix("```").strip()
            store(raw_path, {"receipt":str(Path(reply["receipt_path"]).relative_to(RUN)),
                             "raw_text":raw_text})
        else:
            store(raw_path, {"receipt":str(Path(reply["receipt_path"]).relative_to(RUN)), "raw":raw})
    correction_path = out/(name+".correction.json")
    saved = load(correction_path if correction_path.exists() else raw_path)
    checklist_receipts=[]
    scale_receipts=[]
    try:
        raw, local_fix = decode_response(saved)
        result = normalize(raw, pmid, context_ids, labels, scope, component_aliases)
    except (ValueError, TypeError, KeyError) as err:
        correction_path = out/(name+".correction.json")
        if not correction_path.is_file():
            # The same reviewer receives only its own original extraction and the original source.
            note = "Your previous output for this same article failed validation: "+str(err)[:250]
            prior = json.dumps(saved.get("raw") or saved.get("raw_text"),ensure_ascii=False)
            revised = provider.call(reviewer,prompt,[*content, {"type":"input_text","text":note+
                "\nRecheck against the source and return a complete, valid JSON response with every field and label as specified. Your own previous response:\n"+prior}],
                pmid+"-"+name+"-qc",max_output_tokens=65536)
            rc = load(Path(revised["receipt_path"]))
            if rc.get("model_returned")!=provider.CATALOG[reviewer] or rc.get("finish_reason") not in ("completed","end_turn","stop"):
                raise ValueError("Incomplete corrective response: "+str(err))
            store(correction_path, {"receipt":str(Path(revised["receipt_path"]).relative_to(RUN)),
                   "raw":revised.get("model_payload"),"raw_text":revised.get("raw_text")})
        saved=load(correction_path)
        raw,local_fix=decode_response(saved)
        try:
            result=normalize(raw,pmid,context_ids,labels,scope,component_aliases)
        except ValueError as issue:
            if str(issue)=="Incomplete JBI checklist":
                checklist_receipts=correct_jbi(reviewer,scope,prompt,content,raw,pmid+"-"+name,out)
            elif str(issue) in {"Invalid ci_lower","Invalid ci_upper","Invalid effect_size"}:
                scale_receipts=correct_ratio_scales(reviewer,prompt,content,raw,pmid+"-"+name,out)
            else:
                raise
            result=normalize(raw,pmid,context_ids,labels,scope,component_aliases)
    store(path, {"pmid":pmid,"reviewer":reviewer,"model":provider.CATALOG[reviewer],
                 "source_and_prompt_signature":sig,"scope":scope, "receipt":saved["receipt"], "assessment":result,
                 "local_json_delimiter_repair":local_fix,"checklist_correction_receipts":checklist_receipts,
                 "measurement_scale_correction_receipts":scale_receipts,"evidence_checks":evidence_checks(result, source_parts)})
    return path.name


def process(article, reuse_signature=None, additional_visual_pages=None, source_packet_correction=None):
    pmid = str(article["pmid"])
    directory = RUN/"articles"/pmid
    manifest_path = directory/"manifest.json"
    out = RUN/"results"/pmid
    completed = out/"paired.json"
    if completed.exists() and not additional_visual_pages and not source_packet_correction:
        pair = load(completed)
        before = len(pair["source_files"])
        if manifest_path.exists():
            add_owned_files(directory,pair,load(manifest_path))
        if (len(pair["source_files"]) != before or not pair.get("downloaded_components_deleted")
                or any((directory/f["filename"]).is_file() for f in pair["source_files"])):
            pair["downloaded_components_deleted"] = False
            store(completed,pair)
            cleaned(directory, pair)
            store(completed, pair)
        return "previously reviewed"
    skip_reason = retrieval_skip_reason(retrieval_checks().get(pmid, {}))
    if skip_reason:
        return skip_reason
    if not manifest_path.exists():
        return "pending retrieval"
    manifest = load(manifest_path)
    if str(manifest.get("pmid")) != pmid:
        raise ValueError("Manifest PMID mismatch")
    files = packet(manifest, directory)
    if not files:
        return "pending complete source"
    from source_packet import parts
    import provider
    labels = [name for name, _, _ in files]
    bodies = []
    source_parts = {}
    for label, path, _ in files:
        source_parts[label] = parts(path, label)
    image_resizing = compact_large_packet(source_parts)
    for label, path, _ in files:
        bodies.append({"type":"input_text","text":f"Component: {label} (file {path.name})"})
        bodies.extend(source_parts[label])
    members = []
    failures = []
    contexts = article["contexts"]
    for scope in sorted({c["scope"] for c in contexts}):
        subset = sorted((c for c in contexts if c["scope"] == scope), key=lambda c: c["context_id"])
        prompt = instructions(scope)
        for start in range(0, len(subset), 5):
            group = subset[start:start+5]
            tasks = [{k:c.get(k) for k in ("context_id","exposure","cancer","outcome")} for c in group]
            context_ids = [c["context_id"] for c in group]
            header = {"pmid":pmid, "title":article["title"], "components":labels, "contexts":tasks}
            content = [{"type":"input_text","text":json.dumps(header, ensure_ascii=False)}, *bodies]
            sig = signature({"header":header, "prompt":prompt, "parts":signature(content),
                             "models": provider.CATALOG, "source_hashes":[h for _,_,h in files]})
            if reuse_signature:
                saved_ref = out/f"haiku-{scope}-{start:03d}-{reuse_signature}.json"
                if not saved_ref.is_file():
                    raise ValueError("Requested checkpoint does not cover this context group")
                old_sig = load(saved_ref)["source_and_prompt_signature"]
                if not all((out/f"{lane}-{scope}-{start:03d}-{old_sig[:12]}.response.json").is_file() for lane in ("luna","haiku")):
                    raise ValueError("Both finished responses are required for offline restoration")
                sig = old_sig
            ledger = out/f"inputs-{scope}-{start:03d}-{sig[:12]}.json"
            if not ledger.is_file():
                image_pages={label:sorted({int(page) for part in component if part["type"]=="input_text"
                             for page in re.findall(r", page (\d+)/\d+ \(visual:",part["text"].splitlines()[0])})
                             for label,component in source_parts.items()}
                upright_pages = {label: sorted({(int(page), int(degrees)) for part in component if part["type"] == "input_text"
                                    for page, degrees in re.findall(r", page (\d+)/\d+ \(visual: [^\n]*?\) \| full page rotated (\d+) degrees clockwise",
                                                                   part["text"].splitlines()[0])})
                                 for label, component in source_parts.items()}
                store(ledger, {"source_and_prompt_signature":sig,"source_hashes":[h for _,_,h in files],
                               "rendered_full_page_rotations_clockwise":upright_pages,
                               "prompt_sha256":signature(prompt),"contexts":context_ids,"rendered_pdf_pages":image_pages,
                               "large_image_packet_resizing":image_resizing,"restored_from_finished_responses":bool(reuse_signature)})
            for reviewer in ("luna","haiku"):
                try:
                    name = assess(reviewer, scope, start, sig, out, pmid, context_ids, labels, prompt, content, source_parts)
                    members.append(name)
                except Exception as err:
                    failures.append(f"{reviewer} {scope} {start}: {err}")
    if failures:
        raise ValueError(" | ".join(failures))
    # One article may have many contexts. Compare exactly what each reviewer covered.
    expected = {c["context_id"] for c in contexts}
    for reviewer in ("luna","haiku"):
        ids = [r["context_id"] for name in members if name.startswith(reviewer+"-")
               for r in load(out/name)["assessment"]["results"]]
        if len(ids) != len(expected) or set(ids) != expected:
            raise ValueError("Incomplete paired extraction")
    pair = {"pmid":pmid, "contexts":len(expected),"results":members,
            "source_files":[{"component":label, "filename":str(p.relative_to(directory)), "sha256":h} for label,p,h in files],
            "source_manifest_sha256":sha(manifest_path), "downloaded_components_deleted":False}
    # Retrieval may keep an accompanying publisher page as well as the main PDF.
    # Remove only run-created, hash-matching body copies explicitly recorded in the manifest.
    names = {f["filename"] for f in pair["source_files"]}
    for page in manifest.get("source_pages", []):
        base = page.get("path") or page.get("retrieved_path")
        if not base or not page.get("sha256"):
            continue
        path = next((p for p in [RUN/base,directory/base] if p.is_file()), None)
        if path and not path.is_symlink() and path.resolve().is_relative_to(directory.resolve()) and sha(path) == page["sha256"]:
            rel = str(path.resolve().relative_to(directory))
            if rel not in names:
                pair["source_files"].append({"component":"publisher_page","filename":rel,"sha256":page["sha256"]})
                names.add(rel)
    current = load(manifest_path)
    check_files = packet(current, directory)
    if [(l,h) for l,_,h in check_files] != [(l,h) for l,_,h in files]:
        raise ValueError("Source components changed during review")
    add_owned_files(directory,pair,current)
    pair["source_manifest_sha256"] = sha(manifest_path)
    if additional_visual_pages and completed.exists():
        prior=load(completed)
        if prior.get("results")!=members:
            old=out/"layout_verification"/("previous-"+signature(prior["results"])[:12]+".json")
            store(old,prior)
            pair["additional_visual_verification"]={"pages":list(additional_visual_pages),
                "previous_pair":str(old.relative_to(RUN)),"reason":"Verified updated table-page images in both model packets"}
    if source_packet_correction and completed.exists():
        prior=load(completed)
        if prior.get("results")!=members:
            old=out/"source_packet_history"/("previous-"+signature(prior)[:12]+".json")
            store(old,prior)
            pair["source_packet_correction"]={"changes":list(source_packet_correction),
                "previous_pair":str(old.relative_to(RUN)),
                "previous_pair_signature":signature(prior)}
    store(completed,pair)
    cleaned(directory,pair)
    store(completed,pair)
    return "paired and cleaned"


def review_exclusively(article, reuse_signature=None, additional_visual_pages=None, source_packet_correction=None):
    locks = RUN/"locks"
    locks.mkdir(exist_ok=True)
    with (locks/(article["pmid"]+".lock")).open("a") as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return "review in progress"
        return process(article, reuse_signature, additional_visual_pages, source_packet_correction)


def main():
    options = argparse.ArgumentParser()
    options.add_argument("--pmid", action="append")
    options.add_argument("--workers", type=int, default=2)
    options.add_argument("--reuse-paired-output", metavar="SIGNATURE", help="offline restore two finished pilot responses")
    options.add_argument("--verified-main-hash", help="expected full SHA256 of the main source reviewed in the pilot")
    options.add_argument("--source-packet-correction", action="append",
                         help="re-run completed pair after an identified source packet omission; preserves the earlier pair")
    args = options.parse_args()
    if args.reuse_paired_output:
        if not args.pmid or len(args.pmid) != 1 or not args.verified_main_hash:
            options.error("offline restoration requires the PMID and independently verified pilot source hash")
        expected = load(RUN/"articles"/args.pmid[0]/"manifest.json")["article"]["sha256"]
        if expected != args.verified_main_hash:
            options.error("pilot source hash differs")
    cohort = load(RUN/"cohort.json")["records"]
    wanted = set(args.pmid or [])
    subset = [r for r in cohort if not wanted or r["pmid"] in wanted]
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        future = {pool.submit(review_exclusively,r,args.reuse_paired_output,None,args.source_packet_correction): r["pmid"] for r in subset}
        for f in concurrent.futures.as_completed(future):
            pmid = future[f]
            try:
                status = f.result()
                if status in ("paired and cleaned","previously reviewed"):
                    issue = RUN/"review_issues"/(pmid+".json")
                    if issue.exists():
                        history = issue.parent/"resolved"
                        history.mkdir(exist_ok=True)
                        issue.replace(history/issue.name)
                    if status == "paired and cleaned":
                        print(pmid, status, flush=True)
            except Exception as e:
                status = {"pmid":pmid,"exception":type(e).__name__,"message":str(e)[:450]}
                store(RUN/"review_issues"/(pmid+".json"),status)
                print("Review issue",pmid,status["message"],flush=True)


if __name__ == "__main__":
    main()
