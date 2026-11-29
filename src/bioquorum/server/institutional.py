"""Read institutional metadata and import a researcher-selected source revision."""

from pydantic import BaseModel, ConfigDict
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from bioquorum.application import institutional_sources, source_materials
from bioquorum.application.controls import ResearchControls
from bioquorum.core.institution import Identifier
from bioquorum.server.request_body import read_body


class Scope(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    source_project_id: Identifier
    source_instance: Identifier


class Search(Scope):
    sample_id: Identifier | None = None


class Selection(Scope):
    sample_id: Identifier
    record_id: Identifier
    revision: Identifier


def institutional_routes(controls: ResearchControls) -> list[Route]:
    headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
    base = "/api/institutional-sources"

    async def index(request: Request):
        return JSONResponse({"sources": institutional_sources.sources(controls)}, headers=headers)

    async def search(request: Request):
        body = await read_body(request, Search)
        data = await institutional_sources.search(
            controls,
            request.path_params["source"],
            body.source_project_id,
            body.sample_id,
            expected_source_instance=body.source_instance,
        )
        return JSONResponse(data, headers=headers)

    async def import_revision(request: Request):
        args = request.path_params
        body = await read_body(request, Selection)
        data = await source_materials.import_record(
            controls,
            args["pid"],
            args["source"],
            body.source_project_id,
            body.sample_id,
            body.record_id,
            body.revision,
            expected_source_instance=body.source_instance,
        )
        return JSONResponse(data, headers=headers)

    return [
        Route(base, index),
        Route(base + "/{source}/search", search, methods=["POST"]),
        Route(
            "/api/programs/{pid}/institutional-sources/{source}/import",
            import_revision,
            methods=["POST"],
        ),
    ]
