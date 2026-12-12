"""Immutable choices and a one-literal edit for method comparisons (ADR-057)."""

from __future__ import annotations

import ast
import re
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt, model_validator

from bioquorum.core.refs import VALUE_NAME_PATTERN

Number = StrictInt | Annotated[StrictFloat, Field(allow_inf_nan=False)]
Text = Annotated[str, Field(min_length=1, max_length=500)]
ValueName = Annotated[str, Field(pattern=VALUE_NAME_PATTERN)]
_LITERAL = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class ComparisonVariant(_Frozen):
    label: Text
    parameter: Annotated[
        str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,63}(?:\.[A-Za-z][A-Za-z0-9_]{0,63})?$")
    ]
    baseline: Number
    alternative: Number
    rationale: Text
    discriminator: ValueName | None = None

    @model_validator(mode="after")
    def changed(self) -> Self:
        if self.alternative == self.baseline:
            raise ValueError("The alternative must change the baseline parameter")
        return self


class ComparisonSpec(_Frozen):
    claim_id: Text
    run_id: Text
    metric: ValueName
    unit: str | None = Field(default=None, min_length=1, max_length=40)
    unit_annotation: str | None = Field(default=None, min_length=1, max_length=40)
    unit_basis: Text | None = None
    analysis_unit: Text
    baseline_method: Text
    direction: Literal["above", "below"]
    threshold: Number
    variants: list[ComparisonVariant] = Field(min_length=1, max_length=16)
    author: Text
    origin: Literal["prospective", "backfilled"]
    untested: list[Text] = Field(default_factory=list, max_length=32)

    @model_validator(mode="after")
    def distinct_variants(self) -> Self:
        if (self.unit_annotation is None) != (self.unit_basis is None):
            raise ValueError("A researcher-supplied unit requires its interpretation and basis")
        if self.unit_annotation and self.unit is not None:
            raise ValueError("Unit annotations are only for measurements with no recorded unit")
        if len({v.label.casefold() for v in self.variants}) != len(self.variants):
            raise ValueError("Each variant needs a distinct label")
        if len({(v.parameter, v.alternative) for v in self.variants}) != len(self.variants):
            raise ValueError("Each variant needs a distinct parameter change")
        if any(v.discriminator == self.metric for v in self.variants):
            raise ValueError("The discriminator must be independent of the comparison metric")
        return self

    def decision(self, value: int | float) -> bool:
        return value > self.threshold if self.direction == "above" else value < self.threshold


def _binds(node: ast.AST, name: str) -> bool:
    """Include bindings represented as strings rather than Store names in the AST."""
    if isinstance(node, ast.Name):
        return node.id == name and isinstance(node.ctx, (ast.Store, ast.Del))
    if isinstance(node, ast.alias):
        return (node.asname or node.name.split(".")[0]) in (name, "*")
    if isinstance(node, ast.arg):
        return node.arg == name
    if isinstance(node, ast.MatchMapping):
        return node.rest == name
    return (
        isinstance(
            node,
            (
                ast.FunctionDef,
                ast.AsyncFunctionDef,
                ast.ClassDef,
                ast.MatchAs,
                ast.MatchStar,
                ast.ExceptHandler,
            ),
        )
        and node.name == name
    )


def _check_r_bindings(code: str, parameter: str) -> None:
    """Conservatively reject further writes outside the numeric settings block."""
    # Keep quoted strings whole, since they can be targets of assign(). Ignore
    # operators in their text and in comments. The named setting has been removed.
    tokens = [
        token
        for token in re.findall(
            r"""#[^\n]*|"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|`[^`]*`|[\w.]+|<<-|<-|->>|->|==|\S""",
            code,
        )
        if not token.startswith("#")
    ]
    for i, token in enumerate(tokens):
        if token.strip("\"'`") != parameter:
            continue
        previous = tokens[i - 1] if i else None
        following = tokens[i + 1] if i + 1 < len(tokens) else None
        if (
            following in ("<-", "<<-", "=")
            or previous in ("->", "->>")
            or (
                i >= 2
                and previous == "("
                and tokens[i - 2] in ("assign", "for", "rm", "remove", "function")
            )
        ):
            raise ValueError("The R parameter must have only one unambiguous binding")


def variant_code(code: str, language: str, variant: ComparisonVariant) -> str:
    """Edit one numeric literal, never executing code while preparing a comparison."""
    if language not in ("python", "r"):
        raise ValueError("Method comparison requires recorded Python or R code")
    if "." in variant.parameter:
        if language != "python":
            raise ValueError("Named call arguments require Python code")
        return _replace_call_literal(code, variant)
    operator = "=" if language == "python" else "(?:<-|=)"
    pattern = rf"^{variant.parameter}[ \t]*{operator}[ \t]*(?P<number>{_LITERAL})(?=[ \t]*(?:#[^\r\n]*)?\r?$)"
    matches = list(re.finditer(pattern, code, re.MULTILINE))
    if len(matches) != 1:
        raise ValueError("The parameter needs exactly one top-level numeric assignment")
    match = matches[0]
    if language == "python":
        try:
            tree = ast.parse(code)
        except SyntaxError:
            raise ValueError("The original Python cell could not be parsed") from None
        number_line = code.count("\n", 0, match.start()) + 1
        assignments = [node for node in ast.walk(tree) if _binds(node, variant.parameter)]
        if len(assignments) != 1 or not any(
            isinstance(node, ast.Assign)
            and node.lineno == number_line
            and node.targets == assignments
            for node in tree.body
        ):
            raise ValueError("The parameter needs one unambiguous top-level assignment")
    else:
        # Restrict R to the initial literal parameter block. A matching line inside
        # a multiline string, comment, function or expression must never be edited.
        prefix = code[: match.start()].splitlines()
        preceding = rf"(?:[A-Za-z][\w.]*\s*(?:<-|=)\s*{_LITERAL}\s*)?(?:#.*)?"
        if any(not re.fullmatch(preceding, line.strip()) for line in prefix):
            raise ValueError("R parameters must be declared in the initial numeric settings block")
        _check_r_bindings(code[: match.start()] + code[match.end() :], variant.parameter)
    literal = match["number"]
    original = float(literal) if re.search(r"[.eE]", literal) else int(literal)
    if original != variant.baseline:
        raise ValueError("The baseline parameter does not match its recorded literal")
    return code[: match.start("number")] + str(variant.alternative) + code[match.end("number") :]


def _replace_call_literal(code: str, variant: ComparisonVariant) -> str:
    """Resolve one explicit argument of one uniquely bound local function."""
    function, parameter = variant.parameter.split(".")
    try:
        tree = ast.parse(code)
    except SyntaxError:
        raise ValueError("The original Python cell could not be parsed") from None
    definitions = [
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        and node.name == function
    ]
    references = [
        node for node in ast.walk(tree) if isinstance(node, ast.Name) and node.id == function
    ]
    calls = [
        stmt.value
        for stmt in tree.body
        if isinstance(stmt, ast.Expr)
        and isinstance(stmt.value, ast.Call)
        and stmt.value.func in references
    ]
    indirect_binding = any(
        node not in definitions and _binds(node, function) for node in ast.walk(tree)
    )
    if len(definitions) != 1 or len(references) != 1 or len(calls) != 1 or indirect_binding:
        raise ValueError("The parameter requires one directly called, unambiguous local function")
    definition, call = definitions[0], calls[0]
    if (
        not isinstance(definition, ast.FunctionDef)
        or definition not in tree.body
        or definition.decorator_list
        or definition.lineno >= call.lineno
        or any(isinstance(arg, ast.Starred) for arg in call.args)
        or any(kw.arg is None for kw in call.keywords)
    ):
        raise ValueError("Only an undecorated local function and explicit arguments are supported")
    positional = [arg.arg for arg in [*definition.args.posonlyargs, *definition.args.args]]
    keywords = [arg.arg for arg in [*definition.args.args, *definition.args.kwonlyargs]]
    candidates = [kw.value for kw in call.keywords if kw.arg == parameter and parameter in keywords]
    if parameter in positional and (index := positional.index(parameter)) < len(call.args):
        candidates.append(call.args[index])
    if len(candidates) != 1:
        raise ValueError("The call must explicitly supply the named parameter once")
    if any(_binds(node, parameter) for stmt in definition.body for node in ast.walk(stmt)):
        raise ValueError("The function rebinds the selected parameter")
    node = candidates[0]
    literal = ast.get_source_segment(code, node) or ""
    if not re.fullmatch(_LITERAL, literal) or ast.literal_eval(literal) != variant.baseline:
        raise ValueError("The argument does not match the recorded baseline numeric literal")
    # AST columns are UTF-8 byte offsets even when user code contains non-ASCII.
    lines = code.encode().splitlines(keepends=True)
    offset = sum(map(len, lines[: node.lineno - 1])) + node.col_offset
    raw = code.encode()
    return (
        raw[:offset] + str(variant.alternative).encode() + raw[offset + len(literal) :]
    ).decode()
