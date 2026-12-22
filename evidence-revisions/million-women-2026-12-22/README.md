# Million Women Study, 22 December 2026

The latest eligible report per cohort is the default in the interactive analysis
and Summary. The registry uses two names for a single study, “Million Women
Study” and “UK Million Women Study”. The selection code now recognizes both
names without merging other cohorts or study rounds. The original extracted
measurements and cohort evidence remain available.

## Primary reports

| Study | Alcohol and renal cell carcinoma in the default analysis |
| --- | --- |
| [Allen et al., 2009](https://pubmed.ncbi.nlm.nih.gov/19244173/) | Already outside pooling. The stored effect is a percentage change per 10 g/day. |
| [Allen et al., 2011](https://pubmed.ncbi.nlm.nih.gov/21407222/) | Earlier eligible report, RR 0.76 (0.61–0.96) for at least two versus fewer than one drink per day. The later report now supersedes it. |
| [Floud et al., 2023](https://pubmed.ncbi.nlm.nih.gov/37587405/) | Retained, RR 0.88 (0.83–0.94) per additional drink per day. |

This rule prevents counting the cohort twice. The studies used different
intake contrasts. Selecting all publications still includes the eligible 2011
estimate. A separate comparison with no newer eligible report keeps it as well.

| Alcohol analysis | Previous estimates | Revised estimates |
| --- | ---: | ---: |
| Renal cell carcinoma, combined and dietary | 29 | 28 |
| Kidney and renal pelvis cancer, combined | 39 | 38 |
| Kidney and renal pelvis cancer, dietary | 38 | 37 |

The same changes apply with and without subexposures. The urinary workbook
builder now limits the cohort selection worksheet to the named disease, so
the same Allen–Floud comparison cannot carry over to unrelated workbooks.
The signed-off screening and eligibility decisions remain unchanged.

## Reproduction

Start from V2 commit `60d083861cb17f5bff0c4b9f37168e4b3f1d634d` with the
updated cohort identity code, cohort workbook builder and release script.
Run these commands at the repository root.

```sh
python -m automation.publish_million_women prepare
python -m automation.publish_million_women yes
python -m automation.publish_million_women no
python -m automation.publish_million_women finalize
python sample_size_defaults.py --profile uro --force
```

The release script verifies every changed cohort decision and compares the
numeric worksheets with the previous release. It preserves both prior scope
manifests, binds the unchanged evidence to the revised selection policy and
refreshes source fingerprints for unaffected views. The release receipt lists
the aggregate estimates and file checksums. No new searches or reviews ran.
