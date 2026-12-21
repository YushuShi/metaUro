"""Build the current queue from the two December decisions, without changing the originals."""
import csv
import hashlib
import json
from pathlib import Path

from review_policy import grade, jbi_question, keep_question

ROOT = Path(__file__).resolve().parents[2]
HISTORY = ROOT / "updates/independent_r3"
PAIRS = HISTORY / "2026-12-06"
ORIGINAL = HISTORY / "2026-12-07-adjudicated"
FOLLOWUP = HISTORY / "2026-12-15"
BATCH = HISTORY / "2026-12-21"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save_rows(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def by_context(records):
    mapped = {}
    for record in records:
        cid = record["context_id"]
        if cid in mapped:
            raise ValueError(f"Duplicate comparison {cid}")
        mapped[cid] = record
    return mapped


def check_inputs():
    inputs = {}
    for folder, names in (
        (PAIRS, ["paired_extractions.jsonl"]),
        (ORIGINAL, ["adjudicated_extractions.jsonl", "fields_for_human_review.csv"]),
        (FOLLOWUP, ["independent_reviews.json", "decisions.json", "differences.json"]),
    ):
        manifest = folder / "manifest.json"
        expected = json.loads(manifest.read_bytes())["files"]
        if isinstance(expected, list):
            expected = {r["path"]: r["sha256"] for r in expected}
        for name in names:
            path = folder / name
            if sha(path) != expected[name]:
                raise ValueError(f"Changed review input {path}")
            inputs[str(path.relative_to(ROOT))] = expected[name]
    return inputs


def comparisons():
    pairs = by_context(map(json.loads, (PAIRS / "paired_extractions.jsonl").read_bytes().splitlines()))
    decisions = by_context(map(json.loads, (ORIGINAL / "adjudicated_extractions.jsonl").read_bytes().splitlines()))
    if pairs.keys() != decisions.keys():
        raise ValueError("Paired and adjudicated comparisons differ")
    with (ORIGINAL / "fields_for_human_review.csv").open(encoding="utf-8-sig", newline="") as stream:
        fields = dict(enumerate(csv.DictReader(stream), 2))
    for cid, decision in decisions.items():
        pair = pairs[cid]
        if any(pair[k] != decision[k] for k in ("pmid", "scope", "exposure", "cancer", "source_manifest_sha256")):
            raise ValueError(f"Mismatched source for {cid}")
        requests = {}
        for number in decision["human_review_rows"]:
            row = fields.pop(number)
            if (row["PMID"], row["Exposure"], row["Disease"]) != (
                decision["pmid"], decision["exposure"], decision["cancer"]
            ) or row["Who is correct"] != "Human review":
                raise ValueError(f"Wrong comparison for review row {number}")
            requests[number] = row
        yield ORIGINAL.name, decision, pair["luna"], pair["haiku"], requests
    if fields:
        raise ValueError("Some original review rows have no linked adjudication")

    reviews = json.loads((FOLLOWUP / "independent_reviews.json").read_bytes())
    differences = by_context(json.loads((FOLLOWUP / "differences.json").read_bytes()))
    for decision in json.loads((FOLLOWUP / "decisions.json").read_bytes()):
        cid = decision["context_id"]
        detail = differences.pop(cid)
        item = reviews[decision["pmid"]]
        left, right = [by_context(item["reviews"][lane]["assessment"]["results"])[cid]
                       for lane in ("luna", "haiku")]
        requests = {}
        if bool(decision["human_review_rows"]) != detail["human_review_pending"]:
            raise ValueError(f"Conflicting follow-up status for {cid}")
        if detail["human_review_pending"]:
            question = "Eligibility" if left["decision"] != right["decision"] else "Round 3 JBI grade"

            def label(r):
                return f'{question} — {r["decision"] if question == "Eligibility" else grade(r)}'

            action = ("Review the exposure classification for milk protein under dairy."
                      if question == "Eligibility" else "Review the two full-text checklists to resolve the JBI grade.")
            requests[cid] = {"Exposure": decision["exposure"], "Disease": decision["cancer"],
                             "PMID": decision["pmid"], "Luna's result": label(left),
                             "Haiku's result": label(right), "Who is correct": "Human review",
                             "Suggested fix": action}
        yield FOLLOWUP.name, decision, left, right, requests
    if differences:
        raise ValueError("Unmatched follow-up decisions")


def build(destination=BATCH):
    inputs = check_inputs()
    statuses, queue, jbi_queue = [], [], []
    for batch, decision, left, right, requests in comparisons():
        pending = jbi_pending = 0
        for ref, row in requests.items():
            label = row["Luna's result"].partition(" — ")[0]
            if not keep_question(label, left, right):
                continue
            pending += 1
            jbi_pending += int(jbi_question(label))
            queue.append({**row, "Luna R3 JBI": grade(left), "Haiku R3 JBI": grade(right),
                          "Batch": batch, "Source row or context": ref})
        status = {k: decision[k] for k in ("pmid", "context_id", "scope", "exposure", "cancer", "decision")}
        status.update(luna_jbi=grade(left), haiku_jbi=grade(right), adjudicated_jbi=grade(decision),
                      human_review_pending=str(bool(pending)).lower(),
                      jbi_review_pending=str(bool(jbi_pending)).lower(),
                      original_requests=len(requests), jbi_closed=len(requests)-pending,
                      jbi_pending=jbi_pending, other_pending=pending-jbi_pending, batch=batch,
                      source_manifest_sha256=decision.get("source_manifest_sha256", ""))
        statuses.append(status)
        if jbi_pending:
            a, b = left["jbi"], right["jbi"]
            if a["design"] != b["design"]:
                items = "Different checklists"
            else:
                items = ", ".join(f"Q{i}" for i, (one, two) in
                                  enumerate(zip(a["items"], b["items"], strict=True), 1)
                                  if one["answer"] != two["answer"])
            jbi_queue.append({"PMID": decision["pmid"], "Exposure": decision["exposure"],
                              "Disease": decision["cancer"], "Luna R3": grade(left),
                              "Luna %": a["score_percent"], "Haiku R3": grade(right),
                              "Haiku %": b["score_percent"], "Current grade": grade(decision),
                              "Luna design": a["design"], "Haiku design": b["design"],
                              "Disputed items": items, "Title": decision["title"],
                              "PubMed": f'https://pubmed.ncbi.nlm.nih.gov/{decision["pmid"]}/',
                              "Batch": batch})
    by_context(statuses)
    pending = [r for r in statuses if r["human_review_pending"] == "true"]
    prior = [r for r in statuses if r["original_requests"]]

    def counts(rows):
        return {"articles": len({r["pmid"] for r in rows}), "comparisons": len(rows)}

    report = {"adjudicated": counts(statuses), "previously_pending": counts(prior),
              "pending": counts(pending), "jbi_pending": counts([r for r in statuses if r["jbi_pending"]]),
              "fields": {key: sum(r[key] for r in statuses)
                         for key in ("original_requests", "jbi_closed", "jbi_pending", "other_pending")},
              "input_sha256": inputs}
    destination.mkdir(parents=True, exist_ok=True)
    save_rows(destination / "review_status.csv", statuses)
    save_rows(destination / "fields_for_human_review.csv", queue)
    save_rows(destination / "jbi_for_human_review.csv", jbi_queue)
    report["files"] = {name: sha(destination / name) for name in (
        "review_status.csv", "fields_for_human_review.csv", "jbi_for_human_review.csv")}
    (destination / "manifest.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return report


if __name__ == "__main__":
    print(json.dumps(build(), indent=2))
