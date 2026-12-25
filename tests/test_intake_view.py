"""The intake filter selects estimates. It does not replace study-level facts."""
from copy import deepcopy

import pytest

from intake_view import is_intake_estimate


@pytest.mark.parametrize("kind,evidence,selected", [
    ("dietary_intake", {}, True),
    ("supplement", {"comparison_type": "Vitamin D capsules versus placebo"}, True),
    ("mixed", {"exposure_measurement_supporting_text": "Diet plus supplements"}, True),
    ("mixed", {"comparison_group": "Highest quartile of total calcium intake"}, True),
    ("mixed", {"unit": "μg/day"}, True),
    ("mixed", {"extraction_supporting_text": {"effect_size": "Total calcium: food + supplements"}}, True),
    ("mixed", {"comparison_type": "Score combining serum and dietary folate"}, False),
    ("mixed", {"comparison_group": "Combined plasma and dietary exposure", "unit": "mg/d"}, False),
    ("mixed", {}, False),
    ("human_biospecimen", {"comparison_type": "Plasma selenium before supplementation"}, False),
    ("unclear", {"Title": "A dietary supplement trial"}, False),
    (None, {}, False),
])
def test_intake_selection_by_estimate(kind, evidence, selected):
    row = {"exposure_measurement_type": kind, **evidence}
    before = deepcopy(row)
    assert is_intake_estimate(row) is selected
    assert row == before

