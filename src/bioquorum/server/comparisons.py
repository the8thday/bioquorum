"""Method comparison commands and offline records scoped to a project session."""

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route

from bioquorum.application import (
    comparison_commands,
    comparison_execution,
    comparison_export,
    comparisons,
)
from bioquorum.application.controls import ResearchControls
from bioquorum.core.comparison import ComparisonSpec
from bioquorum.server.request_body import Empty, read_body


def comparison_routes(controls: ResearchControls) -> list[Route]:
    base = "/api/sessions/{sid}/comparisons"
    entry = base + "/{cid}"
    headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}

    async def index(request: Request):
        sid = request.path_params["sid"]
        controls.check_session(sid)
        if request.method == "POST":
            # The full plan may include 16 rationales and 32 untested choices as escaped Unicode.
            spec = await read_body(request, ComparisonSpec, limit=512 * 1024)
            result = await comparison_commands.plan(controls, sid, spec)
            return JSONResponse(result, headers=headers, status_code=201)
        return JSONResponse(
            {"comparisons": comparisons.comparison_records(controls.store, sid)}, headers=headers
        )

    async def read(request: Request):
        sid, cid = request.path_params["sid"], request.path_params["cid"]
        controls.check_session(sid)
        result = comparisons.comparison_record(controls.store, sid, cid)
        response_headers = headers.copy()
        if request.url.path.endswith("/export"):
            format = request.query_params.get("format", "json")
            if format == "html":
                response_headers["Content-Disposition"] = (
                    f'attachment; filename="comparison-{cid}.html"'
                )
                response_headers["Content-Security-Policy"] = (
                    "sandbox; default-src 'none'; style-src 'unsafe-inline'"
                )
                return HTMLResponse(
                    comparison_export.offline_html(result), headers=response_headers
                )
            if format != "json":
                raise ValueError("Unknown comparison export format")
            response_headers["Content-Disposition"] = (
                f'attachment; filename="comparison-{cid}.json"'
            )
        return JSONResponse(result, headers=response_headers)

    async def execute(request: Request):
        sid, cid = request.path_params["sid"], request.path_params["cid"]
        controls.require_active_session(sid)
        await read_body(request, Empty)
        return JSONResponse(await comparison_execution.execute(controls, sid, cid), headers=headers)

    async def run(request: Request):
        params = request.path_params
        return JSONResponse(
            comparison_commands.inspect_run(controls, params["sid"], params["cid"], params["rid"]),
            headers=headers,
        )

    return [
        Route(base, index, methods=["GET", "POST"]),
        Route(entry, read),
        Route(entry + "/execute", execute, methods=["POST"]),
        Route(entry + "/export", read),
        Route(entry + "/runs/{rid}", run),
    ]
