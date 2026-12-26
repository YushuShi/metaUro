"""Check the deployed script rather than a second copy of its event handler."""
import shutil
import subprocess

from bs4 import BeautifulSoup
import pytest

import app as web


@pytest.mark.parametrize("source", ["metaPee", "MetaVir"])
def test_sex_selection_explanation_and_refetch(source):
    client = web.app.test_client()
    settings = BeautifulSoup(client.get("/settings?group=" + source).data, "html.parser")
    note = settings.find(id=settings.select_one("#settings-sex")["aria-describedby"])
    assert ("sex-specific SEER" if source == "metaPee" else "male reference") in note.text
    if source == "metaPee":
        assert "published estimate for both sexes" in settings.text
        assert "opposite sex" in settings.text and "unknown sex" in settings.text
    script = client.get(web.public_prefix(source) + "/static/script.js").get_data(as_text=True)
    assert "studyTableSex = requestedSex;" in script
    assert "if (staleRequest()) return;\n                updateResultsUI(displayedAnalysis" in script
    if not shutil.which("node"):
        pytest.skip("Browser logic check requires Node")
    subprocess.run(["node", "--check"], input=script, text=True, check=True)
    event = script[script.index("let studyTableSex"):script.index("function meetsDefaultJbiThreshold")]
    merge = script[script.index("function mergeCohortSelection"):script.index("function applyFilters")]
    requests = script[script.index("async function requestReanalysis"):script.index("// Update (Re-analyze) Logic")]
    harness = """
        const assert = require('node:assert/strict');
        const listeners = {}, sent = [], renders = [];
        const state = {sex:'both', keep_latest_cohort:true, include_preprints:false};
        const window = {AnalysisSettings:{get:()=>state,ready:Promise.resolve()},
            CaseCounts:{minimum:()=>0}, addEventListener:(key,fn)=>listeners[key]=fn};
        const panel = {classList:{add(){},remove(){},contains(){return true;}}};
        const elements = {loading:panel,results:panel,errorMsg:panel,outcome:{value:'Incidence'}};
        let currentStudies=[], allStudies=[], latestAnalysisRequest=0;
        const selectedDiseaseValue=()=>'Cancer', selectedExposureValue=()=>'Protein';
        const withEvidenceTrack=x=>x, selectedPoolingQuality=()=> 'Moderate+';
        const selectedQualityFilter=selectedPoolingQuality, allowsFairQuality=()=>false;
        const fairQualityRequested=allowsFairQuality, selectedStudiesFromTable=()=>currentStudies;
        const updateResultsUI=data=>renders.push(data.studies[0].Gender);
        const applyFilters=()=>{currentStudies=allStudies.slice();};
        const fetch=async(url,{body})=>{
            const {analysis_settings:{sex},studies}=JSON.parse(body);
            sent.push([url.split('/').pop(),sex,studies?.[0].Gender]);
            return {ok:true,json:async()=>({studies:studies || [{Gender:sex}]})};
        };
    """ + event + merge + requests + """
        (async()=>{
            await runAnalysis();
            for (const sex of ['female','male','both']) {
                state.sex=sex;
                listeners.analysissettingschange();
                await new Promise(setImmediate);
            }
            const expected=['both','female','male','both'];
            assert.deepEqual(renders,expected);
            assert.deepEqual(sent,expected.flatMap(sex=>[['analyze',sex,undefined],['reanalyze',sex,sex]]));
            const pair={'Effect ID':'p',sex_pair:{male:{},female:{}},'Effect Size':0.9,'Lower CI':0.7};
            currentStudies=[pair];allStudies=[pair];
            mergeCohortSelection({studies:[{...pair,'Effect Size':1.05,'Lower CI':0.81}]});
            assert.equal(pair['Effect Size'],1.05);
            assert.equal(pair['Lower CI'],0.81);
        })().catch(err=>{console.error(err);process.exitCode=1;});
    """
    subprocess.run(["node"], input=harness, text=True, check=True)
