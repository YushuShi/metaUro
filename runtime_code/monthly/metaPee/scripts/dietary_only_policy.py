"""User-approved exposure measurement classification, separate from source facts."""
from __future__ import annotations
from copy import deepcopy
from functools import lru_cache
import json
from pathlib import Path
import re
import sys
import unicodedata

ROOT = Path(__file__).resolve().parents[1]
# Materialized workers have their own pinned copy. For direct execution of a
# vendored worker, resolve the shared module from the repository instead.
if ROOT.parent.name == 'monthly' and ROOT.parents[1].name == 'runtime_code':
    sys.path.append(str(ROOT.parents[2]))
AUDIT_FIELDS = (
    'exposure_measurement_type_original', 'exposure_measurement_original_fields',
    'exposure_measurement_overridden', 'exposure_measurement_policy', 'measurement_revision',
)
ALIASES = ('exposure_measurement_type', 'exposure_measurement',
           'Exposure Measurement Type', 'Exposure Measurement', 'Exposure measurement')


def key(value):
    text = unicodedata.normalize('NFKC', str(value or '')).casefold()
    return re.sub(r'[^a-z0-9]+', '_', text).strip('_')


@lru_cache(maxsize=16)
def _config(path, mtime_ns):
    return json.loads(Path(path).read_text())


def config(repo_root=None):
    path = Path(repo_root or ROOT) / 'data/dietary_only_exposures.json'
    return _config(str(path), path.stat().st_mtime_ns)


def is_dietary_only_exposure(exposure, repo_root=None):
    return key(exposure) in {key(name) for name in config(repo_root)['exposures']}


def exposure_for(record):
    return (record.get('hierarchy_requested_exposure') or record.get('Displayed Exposure')
            or record.get('displayed_exposure') or record.get('exposure')
            or record.get('Exposure') or record.get('Direct Exposure')
            or record.get('direct_exposure'))


def apply_row(record, exposure=None, repo_root=None, *, inplace=False):
    """Annotate one row/extraction, using an explicit displayed exposure first.

    Never call this on an immutable source packet. The default returns a copy.
    Only exposure-measurement fields change; eligibility and effect values do not.
    """
    if not isinstance(record, dict):
        return deepcopy(record) if not inplace else record
    row = record if inplace else deepcopy(record)
    # Preserve a reviewed estimate-specific correction ahead of the category default.
    if row.get('measurement_revision'):
        return row
    target = exposure if exposure is not None else exposure_for(row)
    if not target or not is_dietary_only_exposure(target, repo_root):
        return row
    policy = config(repo_root)
    if not isinstance(row.get('exposure_measurement_original_fields'), dict):
        row['exposure_measurement_original_fields'] = {field: deepcopy(row[field]) for field in ALIASES if field in row}
        row['exposure_measurement_type_original'] = deepcopy(row.get('exposure_measurement_type'))
    # A food label alone cannot override a measured specimen, a supplement
    # intervention or a combined dietary and supplemental estimate.
    from measurement_classification import classify_extraction
    resolved = classify_extraction(row)
    if resolved in {'human_biospecimen', 'supplement', 'mixed'}:
        row['exposure_measurement_type'] = resolved
        for field in ALIASES[1:]:
            if field in row:
                row[field] = resolved
        row.pop('exposure_measurement_overridden', None)
        row.pop('exposure_measurement_policy', None)
        row['measurement_revision'] = {'source': 'monthly_measurement', 'classification': resolved}
        return row
    row['exposure_measurement_type'] = 'dietary_intake'
    for field in ALIASES[1:]:
        if field in row:
            row[field] = 'Dietary intake only' if field[0].isupper() else 'dietary_intake'
    row['exposure_measurement_overridden'] = True
    row['exposure_measurement_policy'] = {
        'id': policy['policy_id'], 'version': policy['version'],
        'source': policy['source'], 'exposure': str(target),
        'label': 'Dietary intake only',
        'reason': 'User-approved classification for this exposure; original source classification is retained.',
    }
    return row


def apply_record(record, exposure=None, repo_root=None, *, inplace=False):
    """Apply to one effective screening record and its extraction/extra estimates.

    Raw model response, request, history, and audit fields are never traversed.
    """
    if not isinstance(record, dict):
        return deepcopy(record) if not inplace else record
    result = record if inplace else deepcopy(record)
    target = exposure if exposure is not None else exposure_for(result)
    apply_row(result, target, repo_root, inplace=True)
    extraction = result.get('extraction')
    if isinstance(extraction, dict):
        result['extraction'] = apply_record(extraction, target, repo_root, inplace=True)
    for field in ('additional_records', 'additional_extractions'):
        if isinstance(result.get(field), list):
            result[field] = [apply_record(child, target, repo_root, inplace=True) for child in result[field]]
    return result


def prompt_note(exposure=None, repo_root=None):
    if exposure is not None and not is_dietary_only_exposure(exposure, repo_root):
        return ''
    target = str(exposure) if exposure is not None else 'approved food and botanical exposures'
    return ('PROJECT EXPOSURE-MEASUREMENT RULE: For '+target+', dietary_intake is the default only. '
            'Record the actual source of the estimate, including any measured specimen, supplement, '
            'or combined food and supplement intake. Cite the measurement in the evidence notes. '
            'This rule does not change eligibility, quality, effect values, or study design.')


# Descriptive aliases for adapters in the individual repositories.
apply_dietary_only_policy = apply_record
is_dietary_only = is_dietary_only_exposure
PROMPT = prompt_note()
