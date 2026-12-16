"""Exercise the December 15 release through the website's combined incidence endpoint."""
import math
from pathlib import Path

from app import app
from automation.sync_sources import write
from source_worker import close_workers

OUTPUT = Path(__file__).resolve().parents[2]/"updates/independent_r3/2026-12-15/website_checks.json"
SLOPE = "Linear regression coefficient (β)"
FIELDS = ("Effect Type", "Effect Size", "Lower CI", "Upper CI", "Sample Size", "Settings Pooling Selected")
CHECKS = (
    ("urinary", "Bladder cancer", "Alcohol", "11159145", ("IRR", 1.63, 1.08, 2.47, None, True)),
    ("urinary", "Bladder cancer", "Processed meat intake", "23775870", ("OR", .97, .74, 1.27, None, True)),
    ("urinary", "Kidney and renal pelvis cancer", "Iron", "12670522", ("OR", 1.12, .24, 5.17, 72, True)),
    ("urinary", "Bladder cancer", "Anti-inflammatory diet", "41914981", ("HR", .74, .61, .89, 79292, True)),
    ("prostate", "Prostate cancer", "Vitamin D", "26047130", ("OR", 1.53, .70, 3.45, None, True)),
    ("prostate", "Prostate cancer", "Dairy", "20150635", (SLOPE, None, None, None, None, False)),
    ("urinary", "Renal cell carcinoma", "Alcohol", "33283531", (SLOPE, .10, None, None, None, False)),
    ("urinary", "Renal cell carcinoma", "Processed meat intake", "33283531", (SLOPE, .11, None, None, None, False)),
)


def check():
    app.config["TESTING"] = True
    client = app.test_client()
    results = []
    for mode in ("yes", "no"):
        for source, disease, exposure, pmid, expected in CHECKS:
            request = dict(disease=disease, exposure=exposure, outcome="Incidence",
                           exclude_meta=True, include_subexposures=mode)
            response = client.post(f"/evidence/{source}/analyze?include_subexposures={mode}", json=request)
            data = response.get_json() or {}
            if response.status_code != 200 or data.get("error"):
                raise ValueError((request, response.status_code, data.get("error")))
            row, = (r for r in data["studies"] if str(r["PMID"]) == pmid)
            if tuple(row[k] for k in FIELDS) != expected:
                raise ValueError((pmid, request, expected))
            record = dict(request=request, source=source, pmid=pmid, http_status=response.status_code,
                          study={k:row[k] for k in (*FIELDS,"Quality Score")})
            if pmid == "41914981":
                italian, = (r for r in data["studies"] if str(r["PMID"]) == "27693878"
                            and r["Settings Pooling Selected"])
                if not math.isclose(italian["Effect Size"], 1/1.97) or italian["Sample Size"] != 1355:
                    raise ValueError("Recheck Italian contrast and population")
                record["selected_27693878"] = {k:italian[k] for k in FIELDS}
            results.append(record)
    write(OUTPUT, results)
    print(len(results), "website checks passed")


if __name__ == "__main__":
    try:
        check()
    finally:
        close_workers()
