# Independent full-text R3 screening

## Current human review queue, December 21, 2026

The [JBI list](../../updates/independent_r3/2026-12-21/jbi_for_human_review.csv) contains 63 comparisons from 34 articles. Each row shows both independent full-text grades, scores, checklist designs and disputed items. The [full queue](../../updates/independent_r3/2026-12-21/fields_for_human_review.csv) preserves individual requests, including all 7,770 questions about other fields. The [status table](../../updates/independent_r3/2026-12-21/review_status.csv) includes every adjudicated comparison, including closed ones.

Keep JBI questions only when one full-text reviewer gave Fair and the other gave Moderate or Good for the same comparison. The two R3 grades govern all JBI prompts, including earlier R2 grade prompts. A missing grade from an exclusion cannot form a split. Eligibility, estimates, sampling and other questions stay open independently. Mark the article closed only when every comparison has no pending questions. The original reviews, reported grades, estimates and pooling decisions remain unchanged.

The December 7 and 15 batches had 9,405 open field requests. The new rule closed 1,511 JBI requests. Of the 7,894 remaining requests, 124 are JBI prompts. The article count with any pending question fell from 429 to 404. Older dated tables retain their original row numbers and dispositions.

To reproduce this revision, start from V2 commit `ae09802bba3646bb00e9c5e139167f82d4ee14ef` with the December 21 automation code. Run the following commands at the repository root. The installer checks the December 15 parent index. Finalization checks that only exclusion flags and their dependent hashes changed before updating the four summary manifests.

```sh
python automation/independent_r3/review_queue.py
python automation/independent_r3/install_review_status.py
python automation/independent_r3/finalize_review_status.py
```

## December 15 follow-up

The [review report](../../updates/independent_r3/2026-12-15/README.md) covers four new paired article reviews and three pooling corrections using existing estimates. The earlier December files retain their original dispositions. For current coverage and open material requests use [article_status.json](../../updates/independent_r3/2026-12-15/article_status.json).

To reproduce the release, start in an isolated checkout of `6f6a80f5138ef932e5e5606ba954f4474ab59b5c` with this revision's `automation/independent_r3/` scripts and the December 15 review inputs (`independent_reviews.json`, `costs.json`, `cleanup.json` and the report in `updates/independent_r3/2026-12-15/`). The following steps use the saved paired results without submitting new requests. Each projection runs in a separate Python process. After installing both overlays, the two summary modes may run concurrently. Wait for both modes and the website checks to finish before finalization.

```sh
export PYTHONPATH="$PWD"
export MPLBACKEND=Agg
script=automation/independent_r3/publish_followup.py
python "$script" resolve
python "$script" projection metaPee
python "$script" projection MetaVir
python "$script" install
python "$script" summaries yes
python "$script" summaries no
python automation/independent_r3/check_followup_website.py
python "$script" finalize
```

For a new paid extraction, supply a private `METAURO_R3_RUN` outside the checkout. `review_followup.py` takes the verified Maastricht PDF path and PMID 11159145, or a retrieval directory with source manifests and the other three PMIDs. `check_followup_tables.py` takes the original publisher PDF for PMID 33283531. The `export` step takes the private run directory and writes the paired responses and billing records used by `resolve`. The article files must be reacquired after cleanup.

## Original December batch

The December 2026 run covers 465 journal articles selected from the November 27 V2 release. Each PMID may contribute several exposure–cancer comparisons. The release manifest records the number with completed independent reviews, the original selection criteria and the checksum of each output.

`cohort.json` identifies the 897 comparisons, their R2 decisions, quantitative-field flags and JBI grades. `paired_extractions.jsonl` contains both eligibility decisions, all reported primary and secondary estimates with source locations, and the design-specific JBI item responses for each completed comparison. `field_comparison.csv` compares primary values and identifies differences in the selected population or contrast. `article_status.csv` includes every selected PMID. Per-request reported charges and token counts are in `cost_ledger.csv`.

`retrieval_checks.json` records the December 7 follow-up on the 44 articles that still needed a full text, supplement or table. It includes the original publication language from PubMed, the available evidence about the full-text format and the publisher or archive address opened for each English article. To reproduce the status or resume screening, place this file in the working run directory. `review.py` skips articles with a documented language or image-only exclusion. The status table distinguishes those skips from pending retrievals and completed paired reviews. An unverified format means the original full text still needs inspection.

The December 7 manual-download batch has its own workbook and manifest in `updates/independent_r3/2026-12-07-manual/`. Its nine articles are included in the cumulative R3 extractions. To regenerate the historical workbook, run `build_discrepancy_workbook.mjs` with Node and the `@oai/artifact-tool` package. Pass the batch manifest to `--samples`, `paired_extractions.jsonl` from commit `feb7033a` to `--source`, the batch’s `interpretations.json` to `--notes`, and the workbook path to `--output`. The batch manifest records the reviewed source hashes, models, charges and workbook checksum.

## Completing missing uncertainty

`quantitative_completion.py` checks each estimate independently using the saved source locators and short evidence excerpts. For odds ratios, risk ratios, hazard ratios and incidence rate ratios it uses a two-sided normal Wald approximation on the log scale. It uses the additive scale for logistic coefficients and other additive estimates with evidence of a Wald test. A missing interval can be estimated from a same-effect unbounded p-value and a non-null point estimate. The default confidence level for a newly calculated interval is 95%. A missing p-value can be estimated from a compatible interval, a known confidence level and the corresponding point estimate. Reported analytic sample size is retained. Without the sampling design and additional information, the confidence interval and p-value identify uncertainty about an effect, while analytic sample size remains undetermined.

The effective fields in `paired_extractions.jsonl` include these calculations. The per-estimate `quantitative_completion` object stores the inputs, method and standard error. It also preserves the value and source of any p-value excluded from the effect-specific field, such as a trend test or a p-value without an extracted point estimate. `field_comparison.csv` flags derived primary values for each reviewer. The signed reviewer responses remain archived in the working run. These conventions follow [Cochrane Handbook §6.3](https://www.cochrane.org/authors/handbooks-and-manuals/handbook/current/chapter-06#section-6-3) and the methods described by [Altman and Bland for computing intervals](https://www.bmj.com/content/343/bmj.d2090) and [computing p-values](https://pubmed.ncbi.nlm.nih.gov/22803193/).

## Journal R3 adjudication

The two uploaded CSVs and the adjudicated extractions are in `updates/independent_r3/2026-12-07-adjudicated/`. CSV rows are matched by PMID, exposure and disease. Their row numbers are retained in the result so each applied correction and unresolved human-review entry can be traced. Pending decisions use the ChatGPT lane, Luna. Corrections concerning a different contrast are kept with evidence for that contrast. Secondary estimates are retained as supporting evidence and the selected primary estimate supplies the default pool.

`apply_adjudication.py` produces the combined decisions. `publish_adjudication.py revise SOURCE` builds the staged source artifacts from the original November source overlays. Run `publish_adjudication.py install SOURCE` to seal the source overlay, then `refresh_adjudicated_caches.py SOURCE` and `publish_adjudication.py install SOURCE` again to refresh and seal its analyses. The central summary generators use the assembled source and the same pooling rule. `verify_adjudication.py` checks source and artifact identities, the two CSV counts, and the relationship between the adjudicated estimates and the published cache rows.

For an eligible journal R3 ratio, the standard error comes from its compatible Wald interval on the log scale. A missing participant count stays blank and the ratio can still contribute to an inverse-variance analysis. The existing quality and cohort rules continue to apply. When the confidence interval is exactly symmetric on the log scale, the geometric mean of its bounds gives the point estimate up to reporting precision.

## Processing

The run used gpt-6-luna and claude-haiku-5-5. Both were requested at xhigh effort. The Cornell gateway echoed Luna’s effort. For Haiku it accepted the native Messages request with adaptive thinking and xhigh effort. Each model received the verified article and available scientific supplements and assessed the comparisons independently using the study design checklists in the pinned V2 release.

`source_packet.py` processes the evidence locally. It extracts page text, renders scanned or table-heavy pages, supplies source locations, and handles tables or figures in supported supplement formats. `r3_protocol.py` defines the screening prompt, item-level JBI grading and numeric validation. `review.py` binds each saved response to the source hashes, prompt and model. The private run retains downloaded components through adjudication. Use `apply_adjudication.py` with `--status STATUS.csv` to export the remaining review flags alongside the combined decisions. Preview eligible downloads with `cleanup_reviewed_copies.py --run DIRECTORY --status STATUS.csv` and add `--apply` to remove them. Cleanup checks the source manifest, paired assessments, complete context coverage and file hashes. Any pending question keeps the entire article. The script records removed files in the private paired receipt and preserves reviews and manifests.

When an R2 DOI leads to another article, `doi` identifies the verified publication and `r2_doi` preserves the baseline value. For a paper published within a larger section, `source_container_doi` identifies the section.

For a working run, set `METAURO_R3_RUN` to its private directory containing the cohort, source manifests and downloaded evidence. With the configured Cornell gateway account, `review.py --pmid PMID` reviews a verified source. `summarize.py` refreshes comparisons and gateway totals. `export_review_overlay.py --run DIRECTORY --output DESTINATION` exports the normalized assessments, numbers, source locators, cost ledger and file checksums. Full-text PDFs and any source supplements must be reacquired for a new extraction after source cleanup.

The raw extraction paths used Python with Beautiful Soup, Pillow and openpyxl, Poppler utilities for PDF pages and Tesseract for scans. Some legacy document and specialized image formats also used the local document converters and imagecodecs. The gateway transport uses the sibling metaMelanomaTrials Cornell settings loader and the existing authorized MetaVir configuration.
