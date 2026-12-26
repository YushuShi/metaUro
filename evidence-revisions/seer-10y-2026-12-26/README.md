# Age-60 SEER reference for published metaUro summaries

The starting V2 commit is e7ddfd2b593f81b119175ea398a26e9928f8e17d. This is a change to the summary calculations. The underlying study files, search cutoff, screening history, selected exposure contrasts and eligibility rules are unchanged. The overlay manifests point to the same study evidence. Historical input files can contain previous calculations. The active summary renderer recalculates from study estimates, and the interactive analysis still honors the user's chosen settings.

## Reference population

Use the published 10-year SEER risk starting at age 60, all racial and ethnic groups. For prostate cancer and the evidence restriction excluding aggressive-only estimates the reference is male. For bladder and kidney and renal pelvis cancers the reference is both sexes. Without an exact SEER reference use the rare-disease approximation. Retain the existing exception for aggressive-only estimates inherited by an overall prostate pool. Preserve reported cases and recalculate baseline-derived missing counts when sample size and risk are available.

The summaries use the same default reference across combined and intake-only analyses, both exposure hierarchy settings, both cohort filters and the available reviewed-preprint views. The summary page reads the risk from the relevant source in the published manifest. Interactive settings and user-supplied risks remain available. The planning view also applies the selected population to paired sex estimates.

## Reproduction and verification

Start with a fresh copy of the preceding evidence and the code in this release. Run python -m automation.publish_seer_summaries prepare. Run the yes and no actions to generate the workbooks and localized figures, including reviewed-preprint assets. Regenerate the sample-size defaults with python sample_size_defaults.py --profile uro --force. Run the finalize action and validate the release. Bind the sample-size bundle to the staged revision and include its SHA-256 in the commit trailer.

The baseline audit lists settings and exact catalog matches for each outcome and view. The result changes file compares all workbooks with the preceding release. The same exposure can appear in several views. The manuscript uses yes/cohort_latest without preprints. The impact counts use the precision of each published summary workbook. A confidence limit rounded to 1.00 is distinguishable from a full-precision result in the separate manuscript audit. No new search or screening was performed.

The reviewed-preprint variant was regenerated from the current journal evidence as well. All four earlier preprint records for two exposure contexts have been superseded by full journal adjudications. The active preprint option therefore uses the same journal evidence. Comparisons with the previously exported optional files may include older study-selection changes. This is separate from the baseline-only change to the active manuscript views.
