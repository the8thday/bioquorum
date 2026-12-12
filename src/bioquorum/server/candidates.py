"""Project candidate ledger and explicit researcher commands."""

from typing import Any

from pydantic import RootModel
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from bioquorum.application import candidates, construct_checks, measured
from bioquorum.application.controls import ResearchControls
from bioquorum.server.request_body import read_body


class LedgerCommand(RootModel[dict[str, Any]]):
    """The application validates the command against its operation-specific schema."""


def candidate_routes(controls: ResearchControls) -> list[Route]:
    if controls.demo:
        return []

    async def ledger(request: Request) -> JSONResponse:
        if request.method == "POST":
            command = await read_body(request, LedgerCommand, limit=1024 * 1024)
            data = candidates.apply(controls, command.root)
        else:
            data = candidates.snapshot(controls)
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    async def measurements(request: Request) -> JSONResponse:
        command = await read_body(request, LedgerCommand, limit=1024 * 1024)
        result = await measured.execute(controls, command.root)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    async def checks(request: Request) -> JSONResponse:
        command = await read_body(request, LedgerCommand)
        result = await construct_checks.execute(controls, command.root)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    async def run(request: Request) -> JSONResponse:
        data = candidates.inspect_run(controls, request.path_params["rid"])
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    async def detail(request: Request) -> JSONResponse:
        data = candidates.detail(controls, request.path_params["candidate_id"])
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    return [
        Route("/api/candidates", ledger, methods=["GET", "POST"]),
        Route("/api/candidates/measured", measurements, methods=["POST"]),
        Route("/api/candidates/checks", checks, methods=["POST"]),
        Route("/api/candidates/runs/{rid}", run),
        Route("/api/candidates/{candidate_id}", detail),
    ]
