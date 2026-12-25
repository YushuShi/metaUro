"""The same measurement resolution must apply to both autonomous workers."""
import os
from pathlib import Path
import subprocess
import sys

import pytest

from measurement_classification import classify_extraction

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("fields,expected", [
    ({"exposure_measurement_type": "circulating_biomarker"}, "human_biospecimen"),
    ({"exposure_measurement_type": "dietary_intake", "exposure_subtype": "human_biomarker"}, "human_biospecimen"),
    ({"exposure_measurement_type": "dietary_intake", "exposure_subtype": "supplement"}, "supplement"),
    ({"exposure_measurement_type": "dietary_intake", "comparison_type": "Supplement use vs nonuse"}, "supplement"),
    ({"exposure_measurement_type": "dietary_intake", "extraction_evidence": {
        "comparison": {"excerpt": "Total calcium from food and supplements"}}}, "mixed"),
    ({"exposure_measurement_type": "supplement", "exposure_measurement_supporting_text":
        "Dietary intake by FFQ, excluding supplements"}, "dietary_intake"),
    ({"exposure_measurement_type": "dietary_intake", "evidence": {
        "exposure_measurement": {"excerpt": "Serum lycopene before supplementation"}}}, "human_biospecimen"),
    ({"exposure_measurement_type": "dietary_intake", "comparison_type":
        "FFQ dietary calcium, adjusted for supplement use"}, "dietary_intake"),
    ({"exposure_measurement_type": "dietary_intake", "exposure_subtype": "supplement",
      "measurement_revision": {"source": "review"}}, "dietary_intake"),
    ({"exposure_measurement_type": "mixed_or_unclear", "title": "Serum levels"}, "unclear"),
    ({"exposure_measurement_type": "supplement", "comparison_type":
        "Active β-carotene versus placebo within baseline plasma-lycopene quintile 1"}, "supplement"),
    ({"exposure_measurement_type": "dietary_intake", "exposure_measurement_supporting_text":
        "Measurement included information on smoking habits, alcohol use, diet, and vitamin supplements."},
     "dietary_intake"),
    ({"exposure_measurement_type": "dietary_intake", "exposure_measurement_supporting_text":
        "Dietary intake was measured by FFQ, and data on supplement use were collected by interview."},
     "dietary_intake"),
    ({"exposure_measurement_type": "dietary_intake", "exposure_measurement_supporting_text":
        "Baseline serum alpha-tocopherol, dietary vitamin E"}, "dietary_intake"),
    ({"exposure_measurement_type": "dietary_intake", "comparison_type": "Highest vs lowest serum selenium",
      "exposure_measurement_supporting_text": "Dietary FFQ"}, "human_biospecimen"),
    ({"exposure_measurement_type": "supplement", "exposure_measurement_supporting_text":
        "Dietary lycopene intake estimated from quantitative FFQ; supplements were not included."}, "dietary_intake"),
    ({"exposure_measurement_type": "mixed", "exposure_measurement_supporting_text":
        "Dietary information was recorded using an FFQ"}, "mixed"),
])
def test_resolve_estimate(fields, expected):
    assert classify_extraction(fields) == expected


@pytest.mark.parametrize("scope", ["MetaVir", "metaPee"])
def test_native_worker_measurement(scope, tmp_path):
    # Native modules use the same package names. Isolate their import paths.
    code = """
import sys
from scripts import monthly_evidence_update as monthly, dual_screening as screening
from scripts import dietary_only_policy as policy, display_eligibility

enum = screening._extraction_schema()['properties']['exposure_measurement_type']['enum']
assert {'mixed', 'supplement'} <= set(enum)
assert policy.apply_row({}, 'Berries')['exposure_measurement_type'] == 'dietary_intake'
reviewed = {'measurement_revision': {'source': 'review'}, 'exposure_measurement_type': 'supplement'}
assert policy.apply_row(reviewed, 'Berries') == reviewed
for raw, expected in [('circulating_biomarker', 'human_biospecimen'), ('mixed', 'mixed'), ('supplement', 'supplement')]:
    item = {'pmid': '1234', 'cancer': 'Bladder cancer' if sys.argv[1] == 'metaPee' else 'Prostate cancer',
            'exposure': 'Berries', 'jbi': {'grade': 'Good'},
            'extraction': {'effect_type': 'OR', 'effect_size': 1.2, 'ci_lower': 1.1, 'ci_upper': 1.3,
                           'total_n': 1000, 'cases': 100, 'exposure_measurement_type': raw}}
    assert monthly.study_row(item)['exposure_measurement_type'] == expected
    assert display_eligibility.display_row(item)['exposure_measurement_type'] == expected
    projected = policy.apply_record(item)
    assert item['extraction']['exposure_measurement_type'] == raw
    assert projected['extraction']['exposure_measurement_type'] == expected
    assert policy.apply_record(projected) == projected
    assert monthly.study_row(projected)['measurement_revision']['classification'] == expected
"""
    env = dict(os.environ, MPLBACKEND="Agg", PYTHONDONTWRITEBYTECODE="1")
    env.setdefault("MPLCONFIGDIR", str(tmp_path / "mpl"))
    subprocess.run([sys.executable, "-B", "-c", code, scope], check=True, timeout=90,
                   cwd=ROOT / "runtime_code/monthly" / scope, env=env)
