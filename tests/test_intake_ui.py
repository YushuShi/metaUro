"""The sealed study list, evidence filter and summary use the same intake group."""
import json
import shutil
import subprocess
from types import SimpleNamespace

from bs4 import BeautifulSoup
import pytest

import app as web
from intake_ui import INTAKE_LABEL


@pytest.mark.parametrize('source', ['metaPee', 'MetaVir'])
def test_intake_filter_includes_supplements_and_joint_intake_only(monkeypatch, source):
    rows = [
        {'exposure_measurement_type': 'dietary_intake'},
        {'exposure_measurement_type': 'supplement'},
        {'exposure_measurement_type': 'mixed', 'comparison_type': 'Total calcium from food and supplements'},
        {'exposure_measurement_type': 'mixed', 'comparison_type': 'Joint dietary and plasma vitamin C score'},
        {'exposure_measurement_type': 'human_biospecimen'},
        {'exposure_measurement_type': 'unclear'},
    ]
    def request(path, **kwargs):
        if path == '/':
            template = web.ROOT / 'sources' / source / 'templates/index.html'
            return 200, [('Content-Type', 'text/html')], template.read_bytes()
        return 200, [('Content-Type', 'application/json')], json.dumps({'studies': rows}).encode()

    monkeypatch.setitem(web.workers, source, SimpleNamespace(request=request))
    client = web.app.test_client()
    prefix = web.public_prefix(source)
    page = BeautifulSoup(client.get(prefix + '/').data, 'html.parser')
    options = page.select('#filter-exposure-type option')
    assert [o['value'] for o in options] == ['Anything', INTAKE_LABEL, 'Human biospecimen only']
    assert options[1].text == INTAKE_LABEL
    result = client.post(prefix + '/analyze', json={}).json['studies']
    assert result == client.post(prefix + '/reanalyze', json={'studies': rows}).json['studies']
    assert [row['exposure_measurement_type'] for row in result] == [row['exposure_measurement_type'] for row in rows]
    assert result[2]['intake_sources_only'] and not result[3]['intake_sources_only']
    script = client.get(prefix + '/static/script.js').get_data(as_text=True)
    assert "exposureType === 'Dietary intake or supplement only'" in script
    assert "exposureType === 'Dietary intake only'" not in script
    assert '<option value="supplement"' in script
    assert "study.intake_sources_only === true ? 'Food + supplements' : 'Mixed sources'" in script
    if shutil.which('node'):
        subprocess.run(['node', '--check'], input=script, text=True, check=True)
        # Run the actual served filter without loading the rest of the UI.
        body = script[script.index('function applyFilters()'):script.index('function selectedDiseaseOption()')]
        code = """
            function clearCohortSelectionForFilters() {}
            function sortCurrentStudies() {}
            function renderStudiesTable() {}
            const elements = {filterQuality: {value: 'All'}};
            let currentStudies;
        """ + body + """
            for (const value of options) {
                elements.filterExposureType = {value};
                applyFilters();
                console.log(JSON.stringify(currentStudies.map(row => allStudies.indexOf(row))));
            }
        """
        setup = 'const allStudies = ' + json.dumps(result) + '; const options = ' + json.dumps([o['value'] for o in options]) + ';'
        output = subprocess.check_output(['node', '-e', setup + code], text=True)
        assert [json.loads(line) for line in output.splitlines()] == [list(range(6)), [0, 1, 2], [4]]


@pytest.mark.parametrize('source', ['metaPee', 'MetaVir'])
def test_intake_summary_and_language_catalog(source):
    html = """<html><head><title>A</title></head><body><main>
        <div class="summary-counts"><span>13 combined exposure estimates</span><span>9 dietary-only estimates</span></div>
        <section aria-labelledby="dietary-heading"><h2 id="dietary-heading">Dietary-intake evidence</h2>
        <p class="summary-plot-unavailable">Insufficient dietary-intake evidence is available for this panel.</p>
        <object aria-label="Dietary protective associations for prostate cancer"></object></section></main></body></html>"""
    with web.app.test_request_context('/summary'):
        page = BeautifulSoup(web.decorate_html(html, source, 'summary'), 'html.parser')
    assert page.select_one('#dietary-heading').text == INTAKE_LABEL
    assert [node.text for node in page.select('.summary-counts span')] == [
        '13 combined exposure estimates', '9 dietary intake or supplement estimates']
    assert 'supplement' in page.select_one('.summary-plot-unavailable').text
    assert 'supplement' in page.select_one('object')['aria-label']
    catalog = web.app.test_client().get(web.public_prefix(source) + '/static/i18n-translations.json').json
    assert set(catalog[INTAKE_LABEL]) == {'zh-CN', 'zh-TW', 'nl', 'ko'}
