"""HTTP adapter for project use cases; domain and storage have no FastAPI imports."""

from typing import Annotated

from fastapi import FastAPI, Path, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..api import read_submission
from .domain import ProjectError, Replacement
from .importing import MAX_ARCHIVE_BYTES, MAX_TOTAL_BYTES
from .service import ProjectService


ProjectID = Annotated[str, Path(pattern=r"^[a-f0-9]{32}$")]
RevisionNumber = Annotated[int, Path(ge=1)]


class ImportBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(min_length=1, max_length=160)
    files: dict[str, str]


class EditBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    file: str
    before: str = Field(min_length=1)
    after: str


class RevisionBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_revision: int = Field(ge=1)
    edits: list[EditBody] = Field(min_length=1, max_length=100)


def _request_schema(model):
    """Inline the small request schema so Swagger can send bodies with raw Request routes."""
    schema = model.model_json_schema()
    definitions = schema.pop("$defs", {})

    def expand(value):
        if isinstance(value, dict):
            if "$ref" in value:
                return expand(definitions[value["$ref"].split("/")[-1]])
            return {key: expand(item) for key, item in value.items()}
        return [expand(item) for item in value] if isinstance(value, list) else value

    return {"requestBody": {"required": True, "content": {"application/json": {"schema": expand(schema)}}}}


async def _json(request, model):
    raw, key = await read_submission(request, maximum=MAX_TOTAL_BYTES * 2 + 65_536)
    try:
        return model.model_validate(raw), key
    except ValidationError:
        raise ProjectError("INVALID_PROJECT_INPUT", "Request does not match the documented project schema.") from None


def add_project_routes(app: FastAPI, service: ProjectService) -> None:
    @app.exception_handler(ProjectError)
    async def project_error(_request: Request, error: ProjectError):
        return JSONResponse({"error": {"code": error.code, "message": str(error)}}, status_code=error.status)

    @app.post("/api/v1/projects", status_code=201, tags=["Projects"], openapi_extra=_request_schema(ImportBody))
    async def import_sources(request: Request):
        body, key = await _json(request, ImportBody)
        return await run_in_threadpool(service.create, body.name, body.files, key=key)

    @app.post("/api/v1/projects/import-zip", status_code=201, tags=["Projects"], openapi_extra={
        "requestBody": {"required": True, "content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}}},
    })
    async def import_archive(request: Request, name: Annotated[str, Query(min_length=1, max_length=160)]):
        if request.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/zip":
            raise ProjectError("INVALID_CONTENT_TYPE", "Send a ZIP as application/zip.", status=415)
        key = request.headers.get("Idempotency-Key")
        if key is not None and not 1 <= len(key.strip()) <= 128:
            raise ProjectError("INVALID_IDEMPOTENCY_KEY", "Use a nonempty Idempotency-Key up to 128 characters.")
        payload = bytearray()
        async for chunk in request.stream():
            payload.extend(chunk)
            if len(payload) > MAX_ARCHIVE_BYTES:
                raise ProjectError("SOURCE_LIMIT", "ZIP exceeds the upload size limit.", status=413)
        return await run_in_threadpool(service.create_zip, name, bytes(payload), key=key)

    @app.get("/api/v1/projects/{project_id}", tags=["Projects"])
    def get_project(project_id: ProjectID):
        return service.get(project_id)

    @app.get("/api/v1/projects/{project_id}/revisions", tags=["Projects"])
    def list_revisions(project_id: ProjectID):
        return {"revisions": service.history(project_id)}

    @app.get("/api/v1/projects/{project_id}/revisions/{revision}", tags=["Projects"])
    def get_revision(project_id: ProjectID, revision: RevisionNumber):
        return service.get(project_id, revision)

    @app.post("/api/v1/projects/{project_id}/revisions", status_code=201, tags=["Projects"], openapi_extra=_request_schema(RevisionBody))
    async def revise(project_id: ProjectID, request: Request):
        body, key = await _json(request, RevisionBody)
        edits = [Replacement(**edit.model_dump()) for edit in body.edits]
        return await run_in_threadpool(service.revise, project_id, body.expected_revision, edits, key=key)

    @app.get("/api/v1/projects/{project_id}/revisions/{revision}/artifacts/{artifact}", tags=["Projects"])
    def download(project_id: ProjectID, revision: RevisionNumber, artifact: str):
        payload, media_type = service.export(project_id, revision, artifact)
        return Response(payload, media_type=media_type, headers={"Content-Disposition": f'attachment; filename="{artifact}"'})
