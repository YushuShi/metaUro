"""Keep evidence analysis requests aligned with the current sex selection."""


def patch_sex_refresh(body):
    """Use the complete study cache when changing sex, even after an empty result.

    The native update button posts checked rows only. This could omit an eligible
    sex-specific alternative or send a pooled row for the previous population.
    Leave archived scripts intact and patch both at the existing serving hook.
    """
    replacements = [
        (b"let lastKeepLatestCohort =", b"let studyTableSex = null;\n    let lastKeepLatestCohort =", 1),
        (b"const sourceChanged=includePreprints!==lastIncludePreprints;",
         b"const sourceChanged=includePreprints!==lastIncludePreprints ||\n"
         b"            (studyTableSex !== null && studyTableSex !== window.AnalysisSettings.get().sex);", 1),
        (b"const staleRequest = () => requestSequence !== latestAnalysisRequest",
         b"const requestedSex = window.AnalysisSettings.get().sex;\n"
         b"        const staleRequest = () => requestedSex !== window.AnalysisSettings.get().sex || "
         b"requestSequence !== latestAnalysisRequest", 2),
        (b"allStudies = Array.isArray(data.studies)",
         b"studyTableSex = requestedSex;\n                allStudies = Array.isArray(data.studies)", 1),
        (b"const data = await requestReanalysis(selectedStudies, analysisContext);",
         b"if (studyTableSex !== null && studyTableSex !== requestedSex) return runAnalysis();\n"
         b"                const data = await requestReanalysis(selectedStudies, analysisContext);", 1),
        # For paired rows the numerical estimate is a function of the selected
        # SEER risks, so the native (PMID, Study, RR, CI) key is not stable.
        (b"const rowKey = row => JSON.stringify(",
         b"const rowKey = row => row.sex_pair && row['Effect ID'] "
         b"? 'pair:' + row['Effect ID'] : JSON.stringify(", 1),
        (b"const row = returned.get(rowKey(study));",
         b"""const row = returned.get(rowKey(study));
            if (row?.sex_pair && study.sex_pair) {
                for (const field of ['Effect Size','Lower CI','Upper CI','Original Effect Size',
                    'Original Lower CI','Original Upper CI','SE','P Value','sex_standardization']) {
                    if (Object.hasOwn(row, field)) study[field] = row[field];
                }
            }""", 1),
    ]
    for old, new, count in replacements:
        if body.count(old) != count:
            raise ValueError(f"Unexpected evidence analysis script at {old!r}")
        body = body.replace(old, new)
    # The urinary script awaits an additional cohort reanalysis before rendering.
    render = b"                updateResultsUI(displayedAnalysis, analysisContext);"
    guard = b"                if (staleRequest()) return;\n"
    if guard + render not in body:
        body = body.replace(render, guard + render, 1)
    # Urinary evidence uses a tooltip and a separate expanded-row heading.
    # A within-study standardized RR is calculated by the app.
    for label in (b"Original effect reported by the paper", b"Original Effect Reported by the Paper"):
        call = b"uiText('" + label + b"')"
        body = body.replace(call, b"study.sex_pair ? uiText('RR calculated from sex-specific estimates') : " + call)
    return body
