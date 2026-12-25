"""Unified API delegates each scope to its own protected evidence worker."""
import json
from pathlib import Path
import sys
import unittest
import importlib.util
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import app

class Worker:
    def __init__(self): self.calls=[];self.panels=[]
    def request(self,**kwargs):
        self.calls.append(kwargs)
        return 200,[],json.dumps(dict(disease='Prostate cancer',baseline_percent=5,panels=self.panels)).encode()

class SampleSizeSummaryTests(unittest.TestCase):
    def test_intake_planning_includes_supplements_but_retains_native_quality_checks(self):
        from sample_size_summary_web import _frame

        def estimate(pmid, measurement, evidence='', quality='Good'):
            return {'PMID': pmid, 'Quality Score': quality, 'Effect Type': 'RR',
                    'Effect Size': .9, 'Lower CI': .8, 'Upper CI': 1.1,
                    'exposure_measurement_type': measurement,
                    'exposure_measurement_supporting_text': evidence}

        rows = [
            estimate('1', 'dietary_intake'),
            estimate('2', 'supplement'),
            estimate('3', 'mixed', 'Total vitamin D from food and supplements'),
            estimate('4', 'human_biospecimen'),
            estimate('5', 'unclear'),
            estimate('6', 'mixed', 'Combined plasma and dietary carotenoid score'),
            estimate('7', 'supplement', quality='Fair'),
        ]
        restricted = _frame(rows, dietary=True)
        self.assertEqual(restricted['PMID'].tolist(), ['1', '2', '3'])
        self.assertEqual(restricted['exposure_measurement_type'].tolist(),
                         ['dietary_intake', 'supplement', 'mixed'])
        self.assertEqual(_frame(rows, dietary=False)['PMID'].tolist(),
                         ['1', '2', '3', '4', '5', '6'])

    def setUp(self):
        # A release-matched default snapshot must not bypass these worker fixtures.
        self.defaults_patch = patch.dict(app.app.config, SAMPLE_SIZE_DEFAULTS_DISABLED=True)
        self.defaults_patch.start()
        self.addCleanup(self.defaults_patch.stop)
        # Delegate contract fixtures do not need to hydrate assembled source files.
        self.catalog_patch=patch.object(app,'scope_catalog',return_value=[
            dict(id='bladder_cancer',label='Bladder cancer',source='metaPee'),
            dict(id='prostate_cancer',label='Prostate cancer',source='MetaVir')])
        self.catalog_patch.start()
        self.addCleanup(self.catalog_patch.stop)
    def test_scope_is_forwarded_to_matching_native_worker(self):
        urinary,prostate=Worker(),Worker()
        with patch.dict(app.workers,metaPee=urinary,MetaVir=prostate):
            response=app.app.test_client().get('/api/sample-size-summary?disease=prostate_cancer&baseline_percent=7&include_subexposures=no')
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json['disease'],'prostate_cancer')
        self.assertFalse(urinary.calls)
        self.assertIn('disease=Prostate+cancer',prostate.calls[0]['path'])
        self.assertIn('baseline_percent=7',prostate.calls[0]['path'])
        self.assertIn('include_subexposures=no',prostate.calls[0]['path'])
    def test_unknown_scope_is_rejected_without_worker_request(self):
        urinary,prostate=Worker(),Worker()
        with patch.dict(app.workers,metaPee=urinary,MetaVir=prostate):
            response=app.app.test_client().get('/api/sample-size-summary?disease=missing')
        self.assertEqual(response.status_code,400)
        self.assertFalse(urinary.calls or prostate.calls)
    def test_native_colors_match_each_immutable_source_summary(self):
        from runtime_code.sample_size_summary_native import _point_style
        from matplotlib.colors import to_hex
        root=Path(app.__file__).resolve().parent
        for source in ['MetaVir','metaPee']:
            path=root/'sources'/source/'scripts/diagnostic_style.py'
            spec=importlib.util.spec_from_file_location('summary_style_'+source,path)
            renderer=importlib.util.module_from_spec(spec);spec.loader.exec_module(renderer)
            for exposure in ['Vitamin D','Vitamin B12','Olive oil intake']:
                color=to_hex(renderer.exposure_color(exposure))
                self.assertEqual(_point_style(exposure,root),dict(label_color=color,dot_color=color))
                self.assertEqual(_point_style(exposure,root,True),dict(label_color='#000080',dot_color=color))
    def test_native_color_metadata_is_forwarded_without_changing_calculations(self):
        urinary,prostate=Worker(),Worker()
        point=dict(exposure='Vitamin D',effect_size=.8,total_n=1000,study_count=3,
                   label_color='#000080',dot_color='#763fac',rct_marker='#',rct_count=2,
                   rct_same_direction_count=1,rct_other_direction_count=1)
        unmarked=dict(exposure='Observational exposure',effect_size=.9,total_n=2000,
                      study_count=2,rct_marker='',rct_count=0,
                      rct_same_direction_count=0,rct_other_direction_count=0)
        prostate.panels=[dict(measurement='all',design='prospective',points=[point,unmarked])]
        with patch.dict(app.workers,metaPee=urinary,MetaVir=prostate):
            response=app.app.test_client().get('/api/sample-size-summary?disease=prostate_cancer')
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json['panels'],prostate.panels)
