# Independent full-text R3 screening

The December 2026 run covers 465 journal articles selected from the November 27 V2 release. Each PMID may contribute several exposure–cancer comparisons. The release manifest records the number with completed independent reviews, the original selection criteria and the checksum of each output.

`cohort.json` identifies the 897 comparisons, their R2 decisions, quantitative-field flags and JBI grades. `paired_extractions.jsonl` contains both eligibility decisions, all reported primary and secondary estimates with source locations, and the design-specific JBI item responses for each completed comparison. `field_comparison.csv` compares primary values and identifies differences in the selected population or contrast. `article_status.csv` includes every selected PMID. Per-request reported charges and token counts are in `cost_ledger.csv`.

`retrieval_checks.json` records the December 7 follow-up on the 44 articles that still needed a full text, supplement or table. It includes the original publication language from PubMed, the available evidence about the full-text format and the publisher or archive address opened for each English article. To reproduce the status or resume screening, place this file in the working run directory. `review.py` skips articles with a documented language or image-only exclusion. The status table distinguishes those skips from pending retrievals and completed paired reviews. An unverified format means the original full text still needs inspection.

## Processing

The run used gpt-6-luna and claude-haiku-5-5. Both were requested at xhigh effort. The Cornell gateway echoed Luna’s effort. For Haiku it accepted the native Messages request with adaptive thinking and xhigh effort. Each model received the verified article and available scientific supplements and assessed the comparisons independently using the study design checklists in the pinned V2 release.

`source_packet.py` processes the evidence locally. It extracts page text, renders scanned or table-heavy pages, supplies source locations, and handles tables or figures in supported supplement formats. `r3_protocol.py` defines the screening prompt, item-level JBI grading and numeric validation. `review.py` binds each saved response to the source hashes, prompt and model. It removes the locally downloaded components after both assessments cover every requested comparison. `cleanup_reviewed_copies.py` checks delayed browser downloads against the hashes from completed reviews and records the removal of matching copies.

When an R2 DOI leads to another article, `doi` identifies the verified publication and `r2_doi` preserves the baseline value. For a paper published within a larger section, `source_container_doi` identifies the section.

For a working run, set `METAURO_R3_RUN` to its private directory containing the cohort, source manifests and downloaded evidence. With the configured Cornell gateway account, `review.py --pmid PMID` reviews a verified source. `summarize.py` refreshes comparisons and gateway totals. `export_review_overlay.py --run DIRECTORY --output DESTINATION` exports the normalized assessments, numbers, source locators, cost ledger and file checksums. Full-text PDFs and any source supplements must be reacquired for a new extraction after source cleanup.

The raw extraction paths used Python with Beautiful Soup, Pillow and openpyxl, Poppler utilities for PDF pages and Tesseract for scans. Some legacy document and specialized image formats also used the local document converters and imagecodecs. The gateway transport uses the sibling metaMelanomaTrials Cornell settings loader and the existing authorized MetaVir configuration.
