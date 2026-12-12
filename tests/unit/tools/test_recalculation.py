"""Only a reproducible dependency of the named value on the actual raw bytes can qualify."""

import pytest

from bioquorum.core.enums import DataKind
from bioquorum.core.refs import NamedValue
from bioquorum.provenance.cas import ContentStore
from bioquorum.tools.recalculation import verify_reduction

MEAN = """import csv, statistics
with open('raw.csv') as f:
    result = statistics.mean(float(row['reading']) for row in csv.DictReader(f))
bq.value('response', result, unit='nM')"""
PANDAS = """import pandas as pd
df = pd.read_csv('raw.csv')
bq.value('response', df['reading'].mean(), unit='nM')"""
R_MEAN = 'd <- read.csv("raw.csv"); bq_value("response", mean(d$reading), "nM")'


def verify(
    tmp_path, code, data=b"reading\n8\n9\n", value=8.5, unit="nM", language="python", corrupt=False
):
    store = ContentStore(tmp_path)
    ref = store.put_bytes(data, kind=DataKind.FILE)
    if corrupt:
        store.path(ref.content_hash).write_bytes(b"reading\n8.5\n8.5\n")
    return verify_reduction(
        store,
        language,
        code,
        [ref],
        ["raw.csv"],
        [NamedValue(name="response", value=value, unit=unit)],
    )


@pytest.mark.parametrize("code,language", [(MEAN, "python"), (PANDAS, "python"), (R_MEAN, "r")])
def test_verified_column_reduction_uses_frozen_data(tmp_path, code, language):
    proof = verify(tmp_path, code, language=language)
    assert proof and (proof.operation, proof.column, proof.rows) == ("mean", "reading", 2)
    assert proof.output.value == 8.5
    assert verify(tmp_path, code, language=language, value=1.24) is None
    assert verify(tmp_path, code, language=language, unit="mg/mL") is None
    assert verify(tmp_path, code, language=language, corrupt=True) is None


@pytest.mark.parametrize(
    "code",
    [
        "bq.value('response', 8.5, unit='nM')",
        MEAN.replace(", result,", ", 8.5,"),
        MEAN.replace("bq.value", "result = 8.5\nbq.value"),
        MEAN.replace("raw.csv", "different.csv"),
        MEAN.replace("'response'", "'something_else'"),
        MEAN.replace("for row in csv.DictReader(f)", "for row in csv.DictReader(f) if False"),
        MEAN.replace("row['reading']", "8.5"),
        "float = lambda x: 8.5\n" + MEAN,
        PANDAS.replace(".mean()", ".mean() * 0 + 8.5"),
        PANDAS.replace("df['reading']", "df['different']"),
    ],
)
def test_coincidence_and_extra_code_do_not_prove_a_dependency(tmp_path, code):
    assert verify(tmp_path, code) is None


@pytest.mark.parametrize(
    "data",
    [
        b"reading\n",
        b"reading,reading\n8,8\n9,9\n",
        b"reading\n8,9\n9,8\n",
        b"reading\nNaN\n",
        b"reading\ninvalid\n",
    ],
)
def test_ambiguous_or_non_numeric_raw_input_is_unverified(tmp_path, data):
    assert verify(tmp_path, MEAN, data) is None


@pytest.mark.parametrize(
    ("operation", "expected"), [("mean", 4), ("median", 3), ("sum", 12), ("min", 1), ("max", 8)]
)
def test_statistic_is_recalculated_before_publication(tmp_path, operation, expected):
    data = b"reading\n1\n3\n8\n"
    for source, lang in ((PANDAS, "python"), (R_MEAN, "r")):
        code = source.replace("mean", operation)
        assert verify(tmp_path, code, data, expected, language=lang)
        assert verify(tmp_path, code, data, expected + 1, language=lang) is None


@pytest.mark.parametrize(
    ("raw", "rounded"), [(b"1e-500", 0), (b"9007199254740993", 9007199254740992), (b"1_000", 1000)]
)
def test_lossy_or_ambiguous_inputs_cannot_certify_a_rounded_value(tmp_path, raw, rounded):
    assert verify(tmp_path, MEAN, b"reading\n" + raw + b"\n", rounded) is None
