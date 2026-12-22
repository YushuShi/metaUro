import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import pandas as pd
import pytest
import summary_outputs

ROOT = Path(__file__).resolve().parents[1]


def test_million_women_study_uses_newest_eligible_report_per_comparison():
    from cohort_identity import normalize_cohort_name, select_latest_cohort_records

    # Exercise actual registry names, plus the earlier report's written name
    # in case its percentage change is ever harmonized to a poolable ratio.
    alcohol = {'Exposure': 'Alcohol', 'Disease': 'Renal cell carcinoma'}
    allen09 = dict(alcohol, PMID='19244173', Year=2009, cohort_name='Million Women Study (MWS)')
    allen11 = dict(alcohol, PMID='21407222')
    floud = dict(alcohol, PMID='37587405')
    coffee = dict(allen11, Exposure='Coffee')
    rows = [allen09, allen11, floud, coffee]
    selected, audit = select_latest_cohort_records(rows, repo_root=ROOT)
    assert selected == [floud, coffee]
    assert {(r['pmid'], r['retained_pmid']) for r in audit['excluded']} == {
        ('19244173', '37587405'), ('21407222', '37587405')}
    assert select_latest_cohort_records(rows, enabled=False)[0] == rows
    assert select_latest_cohort_records([allen11], repo_root=ROOT)[0] == [allen11]
    assert normalize_cohort_name('U.K. Million Women Study') == normalize_cohort_name('million_women_study')
    assert normalize_cohort_name('UK Million Women Study II') != normalize_cohort_name('Million Women Study')
    assert normalize_cohort_name('MWS') != normalize_cohort_name('Million Women Study')


@pytest.mark.parametrize('source', ['MetaVir', 'metaPee'])
def test_final_capture_selects_only_working_frame_and_keeps_rounds(source):
    path = ROOT / 'runtime_code' / source / 'analysis_settings_backend.py'
    spec = importlib.util.spec_from_file_location('cohort_runtime_' + source, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    records = [{'PMID': str(i + 1), 'Study': f'Paper {i}', 'cohort_name': name, 'Year': year,
                'Effect Size': 1.2, 'Lower CI': 1.0, 'Upper CI': 1.5}
               for i, (name, year) in enumerate([('NHS II', 2010), ('NHS II', 2020), ('NHS III', 2018)])]
    records[0].update(Gender='-', Exposure='Historical raw label')
    records[1].update(Gender='Female', Exposure='Current raw label')
    before = copy.deepcopy(records)
    default = pd.DataFrame(records)
    module.capture_pooling_rows(default)
    assert len(default) == 3
    latest = pd.DataFrame(records)
    with module.latest_cohort_pooling(True) as context:
        module.capture_pooling_rows(latest)
    assert latest['PMID'].tolist() == ['2', '3']
    assert len(context['rows']) == 2
    assert context['audit']['excluded_rows'] == 1
    assert records == before


def test_cohort_summary_is_a_separate_optional_directory():
    assert summary_outputs.summary_dir(ROOT, 'MetaVir', 'yes') == ROOT / 'summary/yes/cohort_latest'
    assert summary_outputs.summary_dir(ROOT, 'MetaVir', 'yes', False) == ROOT / 'summary/yes'
    assert summary_outputs.summary_dir(ROOT, 'MetaVir', 'yes', True) == ROOT / 'summary/yes/cohort_latest'
    assert summary_outputs.summary_dir(ROOT, 'metaPee', 'no', True) == ROOT / 'summary/no/cohort_latest'


def test_source_snapshots_remain_exactly_recorded():
    manifest = json.loads((ROOT / 'runtime_code/manifest.json').read_text())
    for source, entry in manifest['sources'].items():
        for filename, hashes in entry['files'].items():
            path = ROOT / 'sources' / source / filename
            assert hashlib.sha256(path.read_bytes()).hexdigest() == hashes['snapshot_sha256']


@pytest.mark.parametrize('source', ['MetaVir', 'metaPee'])
def test_identical_effect_values_keep_precise_cohort_and_forest_flags(source, monkeypatch):
    path = ROOT / 'runtime_code' / source / 'analysis_settings_backend.py'
    spec = importlib.util.spec_from_file_location('precise_cohort_' + source, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    base = {'PMID': '999997', 'Study': 'Old report', 'Year': 2010,
            'Effect Type': 'RR', 'Effect Size': 1.2, 'Lower CI': 1.0, 'Upper CI': 1.5}
    records = [dict(base, **{'Effect ID': 'older-nhs', 'cohort_name': 'NHS II'}),
               dict(base, **{'Effect ID': 'older-hpfs', 'cohort_name': 'HPFS'}),
               dict(base, **{'Effect ID': 'newer-nhs', 'PMID': '999998', 'Study': 'New report',
                             'cohort_name': 'NHS II', 'Year': 2024})]
    settings = module.normalize_settings({'keep_latest_cohort': True}, {})
    context = {'settings': settings, 'baseline': {'p0': .1, 'risk_percent': 10, 'identity_approximation': False}}
    token = module._ACTIVE.set(context)
    try:
        frame = pd.DataFrame(records)
        module.capture_pooling_rows(frame)
    finally:
        module._ACTIVE.reset(token)
    assert frame['Effect ID'].tolist() == ['older-hpfs', 'newer-nhs']
    monkeypatch.setattr(module, '_forest_plots', lambda *args: {})
    monkeypatch.setattr(module, '_diagnostic_plots', lambda *args: {})
    result = module._project({'studies': records, 'headline': {'pooled_es': 1.2, 'ci_low': 1.0, 'ci_upp': 1.5}}, context)
    flags = {row['Effect ID']: (row['cohort_latest_excluded'], row['Settings Pooling Selected']) for row in result['studies']}
    assert flags == {'older-nhs': (True, False), 'older-hpfs': (False, True), 'newer-nhs': (False, True)}
    assert len(result['forest_annotations']) == 3  # two retained estimates plus pooled result
