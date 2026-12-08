"""Recalculate pooled and display results from the installed adjudicated R3 rows."""
from collections import Counter
from contextlib import redirect_stdout
import io
import json
import os
import sys
import warnings

from publish_adjudication import BATCH, ROOT, SCOPES, VERSION
from automation.sync_sources import assembled_source, read, sha, write
from automation.refresh_multicancer_results import clean


def refresh(source):
    source_root = assembled_source(ROOT, source)
    sys.path[:0] = [str(ROOT/"runtime_code"/source), str(source_root)]
    import pandas as pd
    import meta_analysis
    import analysis_settings_backend as settings
    from scripts.subexposure_policy import pooling_rows
    from runtime_code.trend_ci_runtime import install_core, install_completion
    from prostate_scopes import is_scope
    install_core(meta_analysis)
    install_completion()
    output = ROOT/"updates"/source/"versions"/VERSION/"files"
    memo, failures, counts, samples = {}, {}, Counter(), set()
    catalog = read(source_root/"static/seer-baseline.json")
    opts = settings.normalize_settings(None, catalog)
    for path in sorted(output.rglob("*_incidence_true_*.json")):
        packet = read(path)
        rows = packet["studies"]
        candidates = [r for r in pooling_rows(rows) if r.get("disease_hierarchy_pooling_selected") is not False
                      and r.get("disease_scope_pooling_selected") is not False]
        disease = packet.get("disease") or packet["cancer"]
        if is_scope(disease):
            disease = "Prostate cancer excluding aggressive"
        exposure = packet["exposure"]
        saved_headline = packet.get("headline") or {}
        baseline = settings.resolve_baseline(catalog, disease, None, opts)
        if saved_headline.get("baseline_risk") is not None:
            risk = saved_headline["baseline_risk"]
            baseline.update(p0=risk, risk_percent=risk*100, available=True, identity_approximation=False)
        key = json.dumps([disease, exposure, baseline.get("p0"), candidates], sort_keys=True)
        if key not in memo:
            context = {"settings":opts, "baseline":baseline, "disease":disease, "exposure":exposure,
                       "repository":"metaUro", "quality_filter":"Moderate+", "min_cases":0,
                       "pooled_plot_rows":[], "pooled_study_keys":set()}
            if candidates:
                token = settings._ACTIVE.set(context)
                try:
                    with redirect_stdout(io.StringIO()), warnings.catch_warnings():
                        warnings.simplefilter("ignore")
                        result = meta_analysis.perform_meta_analysis(pd.DataFrame(candidates), disease, exposure,
                            outcome="Incidence", exclude_meta=True, df_all=pd.DataFrame(rows), generate_plots=False)
                finally:
                    settings._ACTIVE.reset(token)
            else:
                result = {"headline": None, "summary_html": "<p>No estimates meet the default pooling criteria.</p>"}
            expected_missing_n = [r for r in candidates if r.get("r3_wald_poolable") is True
                                  and r.get("Sample Size") is None]
            if result.get("error"):
                failures[str(path.relative_to(output))] = result["error"]
                result = {"headline": None, "summary_html": "<p>No estimates meet the default pooling criteria.</p>"}
            memo[key] = ({k: clean(v) for k,v in result.items() if k not in {"studies", "screening_stats"}}, len(context["pooled_plot_rows"]))
            counts["calculated_pools"] += 1
            counts["candidate_rows_with_unknown_n"] += len(expected_missing_n)
        updated, pooled = memo[key]
        packet.update(updated, studies=rows, pooled_study_count=pooled)
        for selected in packet.get("all_studies") or []:
            if (selected.get("Settings Pooling Selected") is True
                    and selected.get("r3_wald_poolable") is True and pd.isna(selected.get("Sample Size"))):
                samples.add(selected.get("context_id"))
        if not packet.get("headline"):
            packet["headline"] = None
        # Static images belonged to the previous cache. Graphs rendered from the
        # refreshed study rows are available in the interactive view.
        for name in ("plot_url", "funnel_plot_url", "baujat_plot_url"):
            packet[name] = None
        if isinstance(packet.get("forest_plot"), dict):
            packet["forest_plot"] = {**packet["forest_plot"], "url": None}
        # These are response annotations, not trusted cache inputs.
        packet.pop("_analysis_settings_applied", None)
        packet.pop("analysis_settings", None)
        write(path, packet)
        counts["updated_caches"] += 1
    if source == "metaPee":
        relative = "combined/provisional_ui/manifest.json"
        manifest = read(source_root/relative)
        for path in manifest["protected_source_hashes"]:
            if (output/path).is_file():
                manifest["protected_source_hashes"][path] = sha(output/path)
        manifest["evidence_revision"] = VERSION
        write(output/relative, manifest)
    write(BATCH/f"recalculation_{source}.json", {**counts, "errors":failures,
           "verified_pooled_contexts_with_unknown_n": sorted(x for x in samples if x)})
    print(source, dict(counts), "diagnostic errors", len(failures), flush=True)


if __name__ == "__main__":
    source = sys.argv[1]
    if source not in SCOPES:
        raise ValueError("Unknown source")
    os.environ.setdefault("MPLBACKEND", "Agg")
    refresh(source)
