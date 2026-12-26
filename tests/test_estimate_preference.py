from automation.estimate_preference import choose, contrast, selected, sex


def make(gender, label="continuous", keep=True, **kw):
    return {"PMID": "123", "Gender": gender, "comparison_type": label,
            "subexposure_pooling_selected": keep, "disease_hierarchy_pooling_selected": keep,
            "context_id": "123|Tea|Bladder cancer", **kw}


def run(rows):
    choose(rows, lambda r: r.get("eligible", True))
    assert choose(rows, lambda r: r.get("eligible", True)) == []
    return [r for r in rows if selected(r)]


def test_combined_then_extremes_in_both_orders():
    for reverse in (False, True):
        target = make("women and men", "highest versus lowest quintile", False)
        rows = [make("Male", "high vs low"), make("Female", "high vs low"),
                make("Mixed", keep=False), target]
        assert run(rows[::-1] if reverse else rows) == [target]
        assert all(r["subexposure_pooling_selected"] == r["disease_hierarchy_pooling_selected"] for r in rows)


def test_no_combined_and_no_crossing_between_contexts():
    female = make("Women", "highest vs lowest")
    men = make("Men", "quartile 4 versus quartile 1", False)
    assert run([make("male"), female, men]) == [female, men]
    same = make("Men")
    for args in ({"context_id": "123|Tea|Kidney cancer"}, {"context_id": "123|Coffee|Bladder cancer"},
                 {"PMID": "124"}, {"independent_population_id": "another"},
                 {"exposure_measurement_type": "human_biospecimen"}, {"manual_poolable": False},
                 {"display_only": True}, {"eligible": False}, {"disease_scope_pooling_selected": False},
                 {"disease_hierarchy_parent_context_excluded": True}):
        assert run([same, make("Mixed", "high vs low", False, **args)]) == [same]


def test_ineligible_publications_and_ambiguous_categories():
    assert run([make("male", keep=False), make("Mixed", "high vs low", False)]) == []
    assert sex(make("Female")) == "female"
    assert sex(make("Mixed sex: 784 men and 223 women")) == "both"
    first = make("Mixed", "4–5 days/week versus none")
    other = make("Mixed", "2–3 days/week versus none", False)
    assert run([first, other]) == [first]
    assert contrast(make("Mixed", "moderate vs low")) == "intermediate"
    assert contrast(make("Mixed", "Q4 vs Q1 of quintiles")) != "extremes"


def test_same_population_reviewed_reference():
    first = make("Both sexes", "high vs low", **{"Effect ID": "1"})
    other = make("Mixed", "≥6 days/week versus none", False, **{"Effect ID": "2"})
    choose([first, other], lambda _: True, {"2"})
    assert selected(other) and not selected(first)
