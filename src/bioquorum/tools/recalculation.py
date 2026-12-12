"""Check simple column statistics against a frozen CSV without evaluating cell code."""

import ast
import csv
import io
import re
import statistics
from collections.abc import Sequence
from typing import NamedTuple

from bioquorum.core.enums import DataKind
from bioquorum.core.hashing import code_hash, sha256_bytes
from bioquorum.core.measured import parse_measurement_number
from bioquorum.core.refs import DataRef, NamedValue, VerifiedReduction
from bioquorum.policy.secrets import require_recordable
from bioquorum.provenance.cas import ContentStore

_MAX_BYTES = 4 * 1024 * 1024
_MAX_ROWS = 100_000


class _Column(NamedTuple):
    path: str
    name: str
    operation: str


def _text(node: ast.expr) -> str:
    if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
        raise ValueError
    return node.value


def _variable(node: ast.expr | None) -> str:
    if not isinstance(node, ast.Name):
        raise ValueError
    return node.id


def _call(node: ast.expr, function: str) -> ast.expr:
    if not isinstance(node, ast.Call) or node.keywords or len(node.args) != 1:
        raise ValueError
    if ast.unparse(node.func) != function:
        raise ValueError
    return node.args[0]


def _statistic(expr: ast.expr, source: str, name: str) -> str:
    """Accept a full column, never a filter, expression, literal or lookalike variable."""
    if not isinstance(expr, ast.Call) or expr.keywords:
        raise ValueError
    if source == "pandas":
        if not isinstance(expr.func, ast.Attribute) or expr.args:
            raise ValueError
        series = expr.func.value
        if not isinstance(series, ast.Subscript) or _variable(series.value) != name:
            raise ValueError
        return _text(series.slice)
    if len(expr.args) != 1 or not isinstance(expr.args[0], (ast.GeneratorExp, ast.ListComp)):
        raise ValueError
    items = expr.args[0]
    (loop,) = items.generators
    if loop.ifs or loop.is_async or _variable(_call(loop.iter, "csv.DictReader")) != name:
        raise ValueError
    item = _call(items.elt, "float")
    if not isinstance(item, ast.Subscript) or _variable(item.value) != _variable(loop.target):
        raise ValueError
    return _text(item.slice)


def _python(code: str, output: NamedValue) -> _Column:
    body = ast.parse(code).body
    imports = {}
    while body and isinstance(statement := body[0], ast.Import):
        body.pop(0)
        for module in statement.names:
            if module.name not in ("pandas", "csv", "statistics") or (
                module.asname and module.name != "pandas"
            ):
                raise ValueError
            imports[module.name] = module.asname or module.name
    if (
        "pandas" in imports
        and len(imports) == 1
        and body
        and isinstance(load := body[0], ast.Assign)
    ):
        body.pop(0)
        (target,) = load.targets
        name = _variable(target)
        path = _text(_call(load.value, imports["pandas"] + ".read_csv"))
        source = "pandas"
    elif (
        "csv" in imports
        and "pandas" not in imports
        and body
        and isinstance(block := body[0], ast.With)
    ):
        body.pop(0)
        (opening,) = block.items
        name = _variable(opening.optional_vars)
        path = _text(_call(opening.context_expr, "open"))
        source = "csv"
        body = block.body + body
    else:
        raise ValueError
    if name in {"bq", "csv", "statistics", "float", "sum", "min", "max"}:
        raise ValueError
    last = body.pop()
    if not isinstance(last, ast.Expr) or not isinstance(last.value, ast.Call):
        raise ValueError
    publish = last.value
    if ast.unparse(publish.func) != "bq.value":
        raise ValueError
    label, expr = publish.args
    (unit,) = publish.keywords
    if _text(label) != output.name or unit.arg != "unit" or _text(unit.value) != output.unit:
        raise ValueError
    if body:
        (assign,) = body
        if not isinstance(assign, ast.Assign) or len(assign.targets) != 1:
            raise ValueError
        if _variable(assign.targets[0]) != _variable(expr) or _variable(expr) == "bq":
            raise ValueError
        expr = assign.value
    if not isinstance(expr, ast.Call):
        raise ValueError
    column = _statistic(expr, source, name)
    if source == "pandas" and isinstance(expr.func, ast.Attribute):
        operation = expr.func.attr
    else:
        function = ast.unparse(expr.func)
        if function in ("statistics.mean", "statistics.median") and "statistics" in imports:
            operation = function.split(".")[1]
        elif function in ("sum", "min", "max"):
            operation = function
        else:
            raise ValueError
    return _Column(path, column, operation)


def _r(code: str, output: NamedValue) -> _Column:
    # Only literal, unescaped strings and simple identifiers are part of this grammar.
    found = re.fullmatch(
        r'\s*(?P<frame>[A-Za-z]\w*)\s*<-\s*read\.csv\(\s*"(?P<path>[^"\\\r\n]+)"\s*\)'
        r'[ \t]*(?:;|\r?\n)\s*bq_value\(\s*"(?P<label>\w+)"\s*,\s*'
        r"(?P<op>mean|median|sum|min|max)\(\s*(?P=frame)\$(?P<col>[A-Za-z]\w*)\s*\)"
        r'\s*,\s*(?:unit\s*=\s*)?"(?P<unit>[^"\\\r\n]+)"\s*\)\s*;?\s*',
        code,
    )
    if not found or found["label"] != output.name or found["unit"] != output.unit:
        raise ValueError
    return _Column(found["path"], found["col"], found["op"])


def _numbers(data: bytes, column: str) -> list[float]:
    rows = csv.reader(io.StringIO(data.decode("utf-8"), newline=""), strict=True)
    header = next(rows, [])
    if not column or len(set(header)) != len(header):
        raise ValueError
    index = header.index(column)
    values = []
    for row in rows:
        if len(row) != len(header) or len(values) >= _MAX_ROWS:
            raise ValueError
        parsed = parse_measurement_number(row[index].strip())
        value = float(parsed)
        if value != parsed:
            raise ValueError
        values.append(value)
    if not values:
        raise ValueError
    return values


def verify_reduction(
    cas: ContentStore,
    language: str,
    code: str,
    inputs: Sequence[DataRef],
    paths: Sequence[str],
    values: Sequence[NamedValue],
) -> VerifiedReduction | None:
    """A missing or unsupported proof leaves ordinary run recording unaffected."""
    if len(inputs) != 1 or len(paths) != 1 or len(values) != 1 or len(code) > 16_384:
        return None
    raw, output = inputs[0], values[0]
    if raw.kind != DataKind.FILE or raw.weak_hash or raw.size > _MAX_BYTES or not output.unit:
        return None
    if language not in {"python", "r"} or not isinstance(output.value, (int, float)):
        return None
    try:
        spec = _python(code, output) if language == "python" else _r(code, output)
        if spec.path != paths[0] or spec.operation not in {"mean", "median", "min", "max", "sum"}:
            return None
        # Escape sequences in source literals may decode to a sensitive header.
        require_recordable(spec.name)
        with cas.path(raw.content_hash).open("rb") as stream:
            data = stream.read(_MAX_BYTES + 1)
        if len(data) != raw.size or sha256_bytes(data) != raw.content_hash:
            return None
        numbers = _numbers(data, spec.name)
        match spec.operation:
            case "mean":
                computed = statistics.mean(numbers)
            case "median":
                computed = statistics.median(numbers)
            case "min":
                computed = min(numbers)
            case "max":
                computed = max(numbers)
            case "sum":
                computed = sum(numbers)
            case _:
                return None
        if computed != output.value:
            return None
        return VerifiedReduction(
            input_path=spec.path,
            input_hash=raw.content_hash,
            code_hash=code_hash(code),
            operation=spec.operation,
            column=spec.name,
            rows=len(numbers),
            output=output,
        )
    except (
        SyntaxError,
        ValueError,
        IndexError,
        RecursionError,
        ArithmeticError,
        OSError,
        csv.Error,
    ):
        return None
