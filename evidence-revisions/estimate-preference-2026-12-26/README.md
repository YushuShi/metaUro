# Study estimate selection, December 26, 2026

The revision starts at V2 commit 2ce03554bd85142f950558f3d8b1fa2828f94c7b. It changes the analysis of existing evidence. The search cutoff, original screening ledgers, original reviewer responses and source snapshots remain unchanged.

## Selection

Match the exposure, measurement, cancer outcome and eligible population before ranking the contrasts. Retain the existing quality, outcome, overlap, publication and manual exclusions. For an intake category comparison, use the highest versus lowest groups when available, retaining the actual published reference where necessary. Prefer the most fully adjusted model for that contrast. Do not reinterpret a trend test or an interval for one group as uncertainty for a comparison.

* Both uses the joint estimate reported by a study when available. Otherwise, combine an eligible male and female pair once. A single-sex study remains eligible for Both.
* Male and Female use the matching estimate, then a published joint estimate, then an estimate whose sex is unspecified. An estimate for the opposite sex alone is excluded.
* Prostate cancer retains its male default. Downloads describe the default analysis for their scope.

For the 1:1 target population, convert the sex-specific ratio and CI endpoints using the corresponding sex-specific reference risk. Divide the average exposed risk by the average reference risk. This is equivalent to weighting RRs by the reference risks. When paired risks are unavailable, use the rare-disease approximation and the arithmetic mean of the RRs. A single manual risk gives equal weights after conversion. The log-scale delta-method CI uses independent strata and fixed reference risks. The two source rows remain traceable and do not enter the same pool as their standardized result. Counts shared across strata are counted only once.

## Audit

* reviewed_effects.json records replacement values, additional sex-specific effects, study identifiers and evidence locations. The estimate audit covers available saved rows and the recovered alternatives. It does not establish that every primary article reported all possible subgroups.
* estimate_audit.csv inventories unique effect IDs across both hierarchy modes. The changes files distinguish default overlap selection from screening eligibility. The result changes file compares both measurement views and both cohort settings against the previous V2 workbooks.
* The historical final_status records the screening decision. Current policy_poolable, display_only and selection flags determine the analysis. PMID 19491282 reported standardized incidence ratios against the general population. Its kidney result is now display-only under the existing eligible-measure policy, removing one poolable context. The bladder result was already ineligible.
* review_followup.csv identifies two retained female estimates for which a joint result could not be confirmed, and a highest-versus-lowest estimate supported by a secondary extraction pending primary-table confirmation.

## Reproduction

Use the parent release's evidence with this revision's code and reviewed_effects.json in a fresh checkout. Run python -m automation.publish_estimate_preference prepare, followed by the yes and no steps. Generate the sample size bundle with python sample_size_defaults.py --profile uro --force and run the finalize step. Bind the sample-size bundle to the release tree and include its SHA-256 in the commit trailer. The revision checksums cover the published overlays, all current summaries and the code inventory.
