"""Engine-side knowledge status; no arbitrary MCP tool-execution endpoint."""

from fastapi import FastAPI
from ..service import RequestError
from .client import KnowledgeError


def add_knowledge_routes(app: FastAPI, knowledge):
    @app.get("/api/v1/knowledge/status", tags=["Knowledge"])
    def status():
        return knowledge.status()

    @app.get("/api/v1/knowledge/aws-identity", tags=["Knowledge"])
    def identity():
        try:
            return knowledge.aws_identity()
        except KnowledgeError as error:
            raise RequestError(
                503,
                error.code,
                "AWS account verification is unavailable. Check the MCP connection and credentials.",
            ) from None
