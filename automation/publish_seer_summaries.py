"""Publish age-60, ten-year SEER summaries without rewriting the underlying evidence."""
import csv
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import sys

from automation.autonomous_monthly import summary_inventory, validate_completed_release
from automation.sync_sources import assembled_source, load_overlay, read, sha, write
from automation.publish_intake_view import verify_views
from automation.publish_estimate_preference import impact
from preprint_ui import verify_preprint_summary_asset
from summary_outputs import SOURCES, MODES, ensure_current, summary_dir

ROOT = Path(__file__).resolve().parents[1]
VERSION = 'seer-10y-2026-12-26'
BASE = 'e7ddfd2b593f81b119175ea398a26e9928f8e17d'
AUDIT = ROOT / 'evidence-revisions' / VERSION
PARENT = AUDIT.parent / 'estimate-preference-2026-12-26' / 'release.json'
INDEX = ROOT / 'updates/manifest.json'


def prepare():
    index = read(INDEX)
    if index != read(PARENT)['active_overlay_index']:
        raise ValueError('Unexpected starting release')
    write(AUDIT / 'previous_overlay_index.json', index)
    for source in SOURCES:
        original = load_overlay(ROOT, source)
        manifest = dict(original, run_id=VERSION, summary_reference={
            'source': 'SEER', 'age': 60, 'years': 10,
            'unavailable': 'rare_disease_approximation', 'previous': index['sources'][source]})
        target = INDEX.parent / source / 'versions' / VERSION / 'manifest.json'
        write(target, manifest)
        index['sources'][source] = {'manifest': str(target.relative_to(INDEX.parent)), 'sha256': sha(target)}
    write(INDEX, index)
    for source in SOURCES:
        print(assembled_source(ROOT, source), flush=True)


def build(mode):
    for latest in (True, False):
        for source in ('MetaVir', 'metaPee'):
            if load_overlay(ROOT, source)['run_id'] != VERSION:
                raise ValueError('Prepare the summary revision first')
            print('Building', mode, latest, source, flush=True)
            ensure_current(ROOT, source, mode, keep_latest_cohort=latest)
    for latest in (False, True):
        print('Reviewed preprints', mode, latest, flush=True)
        subprocess.run([sys.executable, '-B', 'scripts/build_preprint_summaries.py',
                        '--source', 'MetaVir', '--mode', mode,
                        *(['--keep-latest-cohort'] if latest else [])], cwd=ROOT, check=True)


def verify_risks():
    """Check every saved view against the release's frozen catalog and settings."""
    reports = []
    for mode in MODES:
        for latest in (True, False):
            for with_preprints in (False, True):
                folder = summary_dir(ROOT, 'MetaVir', mode, latest, with_preprints)
                manifest = read(folder / 'summary_manifest.json')
                if with_preprints and not verify_preprint_summary_asset(folder / 'summary_manifest.json', ROOT):
                    raise ValueError(f'Unverified opt-in summary: {folder}')
                for source, entry in manifest['sources'].items():
                    info = entry['metadata']['summary_baseline']
                    sex = 'male' if source == 'MetaVir' else 'both'
                    if (info['age'], info['years'], info['sex'], info['race'], info['baseline_source']) != (
                            60, 10, sex, 'all_races_ethnicities', 'seer'):
                        raise ValueError(f'Unexpected reference settings in {folder}')
                    catalog = read(assembled_source(ROOT, source) / 'static/seer-baseline.json')
                    for scope in entry['scopes']:
                        label = manifest['scopes'][scope]['label']
                        key = 'prostate_cancer' if scope == 'prostate_cancer_excluding_aggressive' else scope
                        matches = [r['risk_percent'] for r in catalog['records'] if r['disease'] == key
                                   and all(r[field] == info[field] for field in ('age','years','sex','race'))]
                        risk = info['risk_percent'][label]
                        if len(matches) > 1 or risk != (float(matches[0]) if matches else None):
                            raise ValueError((folder, label, risk, matches))
                        reports.append([str(folder.relative_to(ROOT)), scope, sex, 60, 10,
                                        risk, 'SEER' if risk is not None else 'rare-disease approximation'])
    with (AUDIT / 'baseline_audit.csv').open('w', newline='') as stream:
        writer = csv.writer(stream, lineterminator='\n')
        writer.writerow(['view','outcome','sex','age','years','risk_percent','method'])
        writer.writerows(reports)


def finalize():
    verify_views()
    verify_risks()
    parent = read(PARENT)
    if read(AUDIT / 'previous_overlay_index.json') != parent['active_overlay_index']:
        raise ValueError('Unexpected prior release')
    for source in SOURCES:
        previous_path = INDEX.parent / parent['active_overlay_index']['sources'][source]['manifest']
        if load_overlay(ROOT, source)['files'] != read(previous_path)['files']:
            raise ValueError('The study evidence must remain unchanged')
    impact(BASE, AUDIT)
    files = set(parent['code_sha256']) | {
        'automation/publish_seer_summaries.py', 'automation/publish_estimate_preference.py',
        'automation/measurement_impact.py', 'sample_size_summary_web.py', 'static/metauro.css',
        'runtime_code/MetaVir/analysis_settings_backend.py', 'tests/test_seer_summaries.py',
        'tests/test_summary_reader_bindings.py',
        *(str(p.relative_to(ROOT)) for p in AUDIT.iterdir() if p.name != 'release.json')}
    keys = ('schema_version','repository','parent_monthly','parent_audit_artifact_sha256')
    receipt = {key: parent[key] for key in keys}
    receipt.update(revision_id=VERSION, status='completed', completed_at=datetime.now(timezone.utc).isoformat(),
                   active_overlay_index=read(INDEX), baseline_release=BASE, previous_receipt_sha256=sha(PARENT),
                   new_search_performed=False, new_screening_performed=False, estimate_audit=parent['estimate_audit'],
                   summary_sha256=summary_inventory(ROOT), code_sha256={name: sha(ROOT / name) for name in files})
    write(AUDIT / 'release.json', receipt)
    print(validate_completed_release(ROOT))


if __name__ == '__main__':
    action = sys.argv[1]
    if action == 'prepare':
        prepare()
    elif action in MODES:
        build(action)
    elif action == 'finalize':
        finalize()
    else:
        raise SystemExit('Choose prepare, yes, no, or finalize')
