"""Exercise the isolated monthly workers without making model or network calls."""
import os
from pathlib import Path
import subprocess
import sys

import pytest

from automation.independent_r3 import r3_protocol

ROOT = Path(__file__).resolve().parents[1]
WORKERS = ROOT / "runtime_code/monthly"


@pytest.mark.parametrize("scope", ["metaPee", "MetaVir"])
def test_estimate_selection_in_all_review_paths(scope, tmp_path):
    source = (WORKERS / scope / "automation/monthly_profile.py").read_text()
    selection = r3_protocol.constant(source, "ESTIMATE_SELECTION")
    assert selection.index("both sexes") < selection.index("highest versus lowest") < selection.index("most fully adjusted")
    assert selection in r3_protocol.instructions(scope)
    assert "nonoverlapping sex-specific" in selection
    assert "Never change the reference" in selection
    assert "per unit" in selection

    # Both standalone workers use the same module names. Load their actual
    # review prompts and exercise the R2/R3 merge in separate interpreters.
    code = """
from pathlib import Path

from automation import monthly_adjudication as adjudication, monthly_profile
from automation.preprint_recovery.native_protocol import protocol
from scripts import dual_screening as native

scope = Path.cwd().name
preprint = protocol(scope, repo_root=Path.cwd())
for text in [native.SECOND_INSTRUCTIONS, native.FULL_TEXT_INSTRUCTIONS,
             adjudication.INSTRUCTIONS, preprint['native_criteria']]:
    assert monthly_profile.ESTIMATE_SELECTION in text
assert 'UNRESOLVED' in adjudication.INSTRUCTIONS
assert 'ESTIMATE_SELECTION' in {s['constant'] for s in preprint['native_criteria_sources']}

# An unchanged point estimate can hide a different comparison. It is unsafe to
# carry forward a CI, P value or analytic N in that case, even if sex matches.
prior = dict(effect_type='RR', effect_size=0.9, comparison_type='Q3 vs Q1',
             ci_lower=0.7, ci_upper=1.1, total_n=1000, p_value=0.4, ethnicity='NA',
             location='CA', evidence={'confidence_interval': {'excerpt': '0.7–1.1'}})
current = dict(effect_type='RR', effect_size=0.9, comparison_type='Q5 vs Q1',
               evidence={'comparison': {'excerpt': 'Q5 vs Q1'}})
chosen = native._merge_extractions(prior, current)
assert chosen['comparison_type'] == 'Q5 vs Q1'
assert all(chosen.get(k) is None for k in ('ci_lower', 'ci_upper', 'total_n', 'p_value'))
assert not chosen['evidence'].get('confidence_interval')
if scope == 'MetaVir':
    assert chosen['ethnicity'] == 'NA' and chosen['location'] == 'CA'
else:
    def row(sex, effect, measurement='dietary_intake'):
        return dict(gender=sex, exposure_measurement_type=measurement, effect_type='RR',
                    effect_size=effect, evidence={}, comparison_type='Q5 vs Q1')

    men = dict(row('Male', 0.8), total_n=51)
    women = dict(row('Female', 0.6), total_n=59)
    marker = dict(row('Male', 1.3, 'human_biospecimen'), total_n=30)
    joint = row('Mixed', 0.75)
    abstract = {'extraction': men, 'additional_extractions': [women, marker]}
    assert native._merge_extraction_records(abstract, joint, []) == [joint, marker]
    reordered = native._merge_extraction_records(abstract, marker, [joint])
    assert reordered[1:] == [joint] and reordered[0]['total_n'] == 30
    stratified = native._merge_extraction_records(abstract, row('Female', 0.6), [row('Male', 0.8)])
    assert [(r['gender'], r['total_n']) for r in stratified] == [('Female', 59), ('Male', 51), ('Male', 30)]
    assert adjudication._claims(abstract)['additional_records'] == [women, marker]
    assert adjudication._claims(abstract)['extraction']['comparison_type'] == 'Q5 vs Q1'
    try:
        native._merge_extraction_records({}, joint, [men, women])
    except native.ScreeningValidationError as exc:
        assert 'joint estimate' in str(exc)
    else:
        raise AssertionError('A combined estimate and its component rows would be double counted')
"""
    env = dict(os.environ, MPLBACKEND="Agg", PYTHONDONTWRITEBYTECODE="1",
               MPLCONFIGDIR=str(tmp_path / "mpl"))
    subprocess.run([sys.executable, "-B", "-c", code], check=True, timeout=90,
                   cwd=WORKERS / scope, env=env)
