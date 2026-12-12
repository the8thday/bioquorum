import pytest
from pydantic import ValidationError

from bioquorum.core.comparison import ComparisonVariant, variant_code


@pytest.mark.parametrize(
    ("language", "code", "expected"),
    [
        ("python", "cut = 1 # preregistered\nx = 2", "cut = 2 # preregistered\nx = 2"),
        ("r", "cut <- 1\nx <- cut", "cut <- 2\nx <- cut"),
    ],
)
def test_only_declared_literal_changes(language, code, expected):
    v = ComparisonVariant(
        label="Strict", parameter="cut", baseline=1, alternative=2, rationale="Less noise"
    )
    assert variant_code(code, language, v) == expected


@pytest.mark.parametrize(
    ("language", "code"),
    [
        ("python", "cut = 1\ncut = 1"),
        ("python", "cut = 2"),
        ("python", "text = '''\ncut = 1\n'''"),
        ("r", 'label <- "a\ncut <- 1\nb"'),
    ],
)
def test_ambiguous_or_non_assignment_is_rejected(language, code):
    v = ComparisonVariant(
        label="Strict", parameter="cut", baseline=1, alternative=2, rationale="Less noise"
    )
    with pytest.raises(ValueError):
        variant_code(code, language, v)


def test_no_op_and_nonfinite_changes_are_rejected():
    for value in (True, float("inf"), 1):
        with pytest.raises(ValidationError):
            ComparisonVariant(
                label="Strict",
                parameter="cut",
                baseline=1,
                alternative=value,
                rationale="Less noise",
            )


@pytest.mark.parametrize("arguments", ["['β'], 10.0, 200", "['β'], 10.0, min_genes=200"])
def test_retrofit_numeric_call_on_the_recorded_geo_shape(arguments):
    code = f"def run_geo(paths, max_mt, min_genes):\n    return min_genes\nrun_geo({arguments})"
    v = ComparisonVariant(
        label="Stringent",
        parameter="run_geo.min_genes",
        baseline=200,
        alternative=500,
        rationale="Filter",
    )
    assert variant_code(code, "python", v) == code.replace("200", "500")


@pytest.mark.parametrize(
    "extra", ["\nrun_geo([], 20)", "\nrun_geo = other", "\nimport tool as run_geo"]
)
def test_ambiguous_call_or_rebinding_is_rejected(extra):
    code = "def run_geo(paths, cut): pass\nrun_geo([], 20)" + extra
    v = ComparisonVariant(
        label="Strict", parameter="run_geo.cut", baseline=20, alternative=25, rationale="Filter"
    )
    with pytest.raises(ValueError):
        variant_code(code, "python", v)


@pytest.mark.parametrize(
    ("language", "code"),
    [
        ("python", "cut = 1\nfrom math import pi as cut\nn = sum(i > cut for i in range(5))"),
        ("python", "cut = 1\nimport math as cut"),
        ("python", "cut = 1\nfrom params import *"),
        ("python", "cut = 1\ndef cut(): pass"),
        ("python", "cut = 1\nclass cut: pass"),
        ("python", "cut = 1\ntry: pass\nexcept Exception as cut: pass"),
        ("python", "cut = 1\nmatch x:\n    case {'x': x, **cut}: pass"),
        ("python", "cut = 1\ndel cut"),
        ("r", "cut <- 1\ncut <- median(xs)"),
        ("r", "  cut <- 0\ncut <- 1\nx <- cut"),
        ("r", "cut <- 1\nif (TRUE) {cut <<- 0}"),
        ("r", "cut <- 1\ncut = mean(x)"),
        ("r", "cut <- 1\nmedian(xs) -> cut"),
        ("r", 'cut <- 1\nassign("cut", 3)'),
        ("r", "cut <- 1\nfor (cut in xs) print(cut)"),
    ],
)
def test_non_literal_rebinding_must_not_count_as_a_parameter_change(language, code):
    v = ComparisonVariant(
        label="Strict", parameter="cut", baseline=1, alternative=2, rationale="Less noise"
    )
    with pytest.raises(ValueError):
        variant_code(code, language, v)


def test_r_comparisons_and_other_identifiers_are_not_assignments():
    code = "cut <- 1\ncutoff <- 3\nif (cut == cutoff) print('cut = 1') # cut <- 4"
    v = ComparisonVariant(
        label="Strict", parameter="cut", baseline=1, alternative=2, rationale="Less noise"
    )
    assert variant_code(code, "r", v) == code.replace("cut <- 1", "cut <- 2")


def test_named_call_parameter_overwritten_in_function_cannot_change_the_result():
    code = "def analysis(cut):\n    cut = 4\n    return cut\nanalysis(1)"
    v = ComparisonVariant(
        label="Strict", parameter="analysis.cut", baseline=1, alternative=2, rationale="Filter"
    )
    with pytest.raises(ValueError):
        variant_code(code, "python", v)
