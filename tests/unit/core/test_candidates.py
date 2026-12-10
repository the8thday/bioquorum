import pytest

from bioquorum.core.candidates import construct_hash, normalize_regions, variable_differences


def test_sequence_hash_is_a_format_and_named_chain_comparison():
    assert construct_hash("Fab", {"H": "acd", "L": "EG"}) == construct_hash(
        "fab", {"L": "E G", "H": "ACD"}
    )
    assert construct_hash("IgG", {"H": "ACD"}) != construct_hash("Fab", {"H": "ACD"})
    with pytest.raises(ValueError):
        normalize_regions({"VH": "AC3D"})
    assert variable_differences({"VH": "ACD"}, {"VH": "ATD"}) == [
        {"region": "VH", "start": 2, "previous": "C", "replacement": "T"}
    ]


def test_unknown_variable_region_labels_cannot_imply_edits():
    from bioquorum.core.candidates import compare_variable_regions

    assert compare_variable_regions({}, {}) is None
    assert compare_variable_regions({"VH": "ACD", "VL": "TV"}, {"VH": "ACD"}) is None
    assert compare_variable_regions({"A": "ACD"}, {"VH": "ACD"}) is None
    assert compare_variable_regions({"VH": "ACD"}, {"VH": "ACD"}) == []
    assert compare_variable_regions({"VH": "ACD"}, {"VH": "ATD"}) == [
        {"region": "VH", "start": 2, "previous": "C", "replacement": "T"}
    ]


@pytest.mark.parametrize(
    ("value", "unit", "expected"),
    [
        (0.5, "µM", ("500", "nM", True)),
        (100, "ng/mL", ("0.000100", "mg/mL", True)),
        (2, "IU/mL", ("2", "IU/mL", False)),
        (9, "1", ("9", "1", True)),
        (9, "unknown", ("9", "unknown", False)),
        (2, "m", ("2", "m", False)),
        (10**38 + 1, "nM", (str(10**38 + 1), "nM", True)),
    ],
)
def test_only_known_concentration_scales_are_converted(value, unit, expected):
    from bioquorum.core.candidates import normalized_measure

    assert normalized_measure(value, unit) == expected
