"""Authenticated run cost API; estimates never modify Terraform or mark checks as passed."""

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool

from ..api import RunID, read_submission
from .service import MonthlyCostService
from .planning import DEFAULT_USAGE


def add_cost_routes(app: FastAPI, service: MonthlyCostService):
    @app.get("/api/v1/runs/{run_id}/cost", tags=["Monthly cost"])
    def get_cost(run_id: RunID):
        return service.get(run_id)

    @app.post("/api/v1/runs/{run_id}/cost", tags=["Monthly cost"], openapi_extra={
        "requestBody": {"required": True, "content": {"application/json": {"schema": {
            "type": "object", "required": ["usage"], "additionalProperties": False,
            "properties": {"usage": {"type": "object", "required": list(DEFAULT_USAGE),
                "additionalProperties": False, "properties": {
                    key: ({"type": "string", "enum": ["Linux", "Windows"]} if key == "operating_system"
                          else {"type": "number", "minimum": 0}) for key in DEFAULT_USAGE}}},
        }, "example": {"usage": DEFAULT_USAGE}}}},
    })
    async def estimate_cost(run_id: RunID, request: Request):
        body, key = await read_submission(request)
        return await run_in_threadpool(service.calculate, run_id, body, key)
