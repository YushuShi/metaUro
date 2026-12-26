"""The saved summaries must use the same age-60, ten-year risk as Settings."""
import importlib
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace

import pandas as pd
import pytest
from bs4 import BeautifulSoup
from openpyxl import load_workbook

import summary_outputs
from prostate_scopes import LABEL
from automation.measurement_impact import PREFIX


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('source, disease, expected', [
    ('MetaVir', 'Prostate cancer', 0.05453), ('MetaVir', LABEL, 0.05453),
    ('MetaVir', 'Aggressive prostate cancer', None),
    ('metaPee', 'Bladder cancer', 0.00454),
    ('metaPee', 'Kidney and renal pelvis cancer', 0.005199),
    ('metaPee', 'Renal cell carcinoma', None),
    ('metaPee', 'Clear cell renal cell carcinoma', None),
    ('metaPee', 'Urothelial carcinoma of the bladder', None),
])
def test_finite_risk_is_scoped_and_replaces_saved_case_imputations(monkeypatch, source, disease, expected):
    backend = importlib.import_module(f'runtime_code.{source}.analysis_settings_backend')
    monkeypatch.setitem(sys.modules, 'analysis_settings_backend', backend)
    engine = SimpleNamespace(baseline_risk_for_disease=lambda disease: .132,
                             convert_ratio_to_rr=lambda value, kind, risk: value / (1 - risk + risk * value),
                             normalize_effect_type=str.upper)

    def cases(frame, disease):
        assert 'Estimated Cases' not in frame
        return frame.Cases.fillna(frame.N * (engine.baseline_risk_for_disease(disease) or 0))

    renderer = SimpleNamespace(meta_analysis=engine, analysis_cases=cases)
    frame = pd.DataFrame({'Cases': [5, None], 'Estimated Cases': [5, 132], 'N': [1000, 1000]})
    with summary_outputs.summary_risks(renderer, ROOT / 'sources' / source) as info:
        risk = engine.baseline_risk_for_disease(disease)
        assert risk == pytest.approx(expected)
        assert engine.convert_ratio_to_rr(2, 'OR', risk) == pytest.approx(2 / (1 + (expected or 0)))
        assert renderer.analysis_cases(frame, disease).tolist() == pytest.approx([5, 1000 * (expected or 0)])
        assert info['age'] == 60 and info['years'] == 10 and info['baseline_source'] == 'seer'
    assert engine.baseline_risk_for_disease(disease) == .132
    assert renderer.analysis_cases is cases
    assert frame['Estimated Cases'].iloc[1] == 132


@pytest.mark.parametrize('source, scope, label', [
    ('MetaVir', 'prostate_cancer', '5.453%'),
    ('MetaVir', 'prostate_cancer_excluding_aggressive', '5.453%'),
    ('metaPee', 'kidney_and_renal_pelvis_cancer', '0.5199%'),
    ('metaPee', 'bladder_cancer', '0.454%'),
    ('metaPee', 'renal_cell_carcinoma', 'rare-disease approximation'),
    ('MetaVir', 'aggressive_prostate_cancer', 'rare-disease approximation'),
])
def test_saved_summary_discloses_reference_even_with_manual_request(source, scope, label):
    import app
    html = '<html><head><title>Summary</title></head><body><main><form class="summary-scope-form"></form></main></body></html>'
    with app.app.test_request_context(f'/summary?scope={scope}&baseline_source=manual&manual_risk_percent=15'):
        rendered = BeautifulSoup(app.decorate_html(html, source, 'summary'), 'html.parser')
        assert label in rendered.select_one('.summary-reference-risk').get_text(' ', strip=True)


def test_published_prostate_summaries_match_default_planning_rr():
    saved = json.loads((ROOT / 'data/sample_size_defaults.json').read_text())['summaries']
    for name in ['prostate_cancer','prostate_cancer_excluding_aggressive']:
        assert saved[name]['baseline_percent'] == 5.453
        for measurement, panel in [('combined',1),('dietary',3)]:
            points = saved[name]['panels'][panel]['points']
            key = lambda label: re.sub('[^a-z0-9]+', '_', label.lower()).strip('_')
            planning = {key(p['exposure']): p['pooled_rr'] for p in points}
            path = ROOT / 'summary/yes/cohort_latest' / f'{PREFIX}{name}_{measurement}.xlsx'
            book = load_workbook(path, read_only=True, data_only=True)
            try:
                rows = list(book['Sheet1'].values)[1:]
                for exposure, n, rr, *_ in rows:
                    if n >= 2 and key(exposure) in planning:
                        assert rr == pytest.approx(planning[key(exposure)], abs=.00500001)
            finally:
                book.close()
