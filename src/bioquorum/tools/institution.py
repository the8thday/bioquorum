"""Private researcher read tools. Model and MCP registries never receive these commands."""

from bioquorum.connectors.institution import (
    PageReader,
    Query,
    ReadResult,
    Selection,
    SourceConfig,
    read_pages,
)
from bioquorum.core.enums import Actor, PermissionClass
from bioquorum.core.institution import SourceSnapshot
from bioquorum.tools.context import ToolContext
from bioquorum.tools.registry import ToolRegistry
from bioquorum.tools.spec import ToolResult, ToolSpec


def institutional_registry(
    alias: str,
    config: SourceConfig,
    reader: PageReader,
    results: list[ReadResult],
    snapshots: list[SourceSnapshot],
) -> ToolRegistry[None]:
    async def run(query: Query, ctx: ToolContext[None]) -> ToolResult:
        if ctx.actor is not Actor.USER or ctx.session_id is not None:
            raise ValueError(
                "Institutional reads require an explicit project-level researcher action"
            )
        if query.source_id != alias:
            raise ValueError("Source selection differs from the authorized destination")
        report, selected = await read_pages(alias, config, query, reader)
        results.append(report)
        if isinstance(query, Selection):
            if report.status != "complete" or len(selected) != 1:
                return ToolResult.text(
                    report.reason or "The exact source record is absent or ambiguous.",
                    is_error=True,
                )
            snapshots.extend(selected)
        # The authorized application consumes typed results in memory. Neither protocol bodies
        # nor exact sample/record identifiers belong in a provider's tool history.
        return ToolResult.text(
            f"{report.status}; {len(report.records)} permitted records in {report.pages} pages"
        )

    return ToolRegistry[None](
        ToolSpec(
            name,
            "Read permitted records from a configured institution.",
            run,
            PermissionClass.CONNECTOR,
            args_model=model,
            classification_floor=config.clearance,
            target=lambda *_: f"institution:{alias}",
        )
        for name, model in (("institutional_search", Query), ("institutional_read", Selection))
    )
