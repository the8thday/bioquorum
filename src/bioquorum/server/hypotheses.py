"""Researcher commands for a program's competing testable predictions."""

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from bioquorum.application import hypotheses
from bioquorum.application.controls import ResearchControls
from bioquorum.core.hypotheses import HypothesisEdit
from bioquorum.server.request_body import read_body


def hypothesis_routes(controls: ResearchControls) -> list[Route]:
    base = "/api/programs/{pid}/hypotheses"

    async def handle(req: Request):
        pid = req.path_params["pid"]
        if req.method == "GET":
            reply = hypotheses.index(controls, pid, cutoff=req.query_params.get("cutoff"))
            return JSONResponse(reply, headers={"Cache-Control": "no-store"})
        body = await read_body(req, HypothesisEdit)
        reply = await hypotheses.save(controls, pid, body, req.path_params.get("hid"))
        return JSONResponse(reply, status_code=201, headers={"Cache-Control": "no-store"})

    return [
        Route(base, handle, methods=["GET", "POST"]),
        Route(base + "/{hid}/revise", handle, methods=["POST"]),
    ]
