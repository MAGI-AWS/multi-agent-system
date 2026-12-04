"""FastAPI routes for creating runs, submitting answers and downloading artifacts."""

from contextlib import asynccontextmanager
import hmac
import io
import json
from pathlib import PurePosixPath
from typing import Annotated
import zipfile

from fastapi import Depends, FastAPI, Path, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.security import HTTPBearer
from starlette.exceptions import HTTPException

from .service import RequestError, RunService, snapshot


MAX_BODY_BYTES = 40_000
RunID = Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")]
ArtifactName = Annotated[str, Path(pattern=r"^[A-Za-z0-9_.-]{1,80}$")]
ARTIFACT_MEDIA_TYPES = {".json": "application/json", ".drawio": "application/xml"}


def _error(status: int, code: str, message: str | None = None) -> JSONResponse:
    body = {"code": code}
    if message is not None:
        body["message"] = message
    return JSONResponse({"error": body}, status_code=status)


async def read_submission(request: Request, *, maximum: int = MAX_BODY_BYTES) -> tuple[dict, str | None]:
    key = request.headers.get("Idempotency-Key")
    if key is not None and not 1 <= len(key.strip()) <= 128:
        raise RequestError(400, "INVALID_IDEMPOTENCY_KEY", "Idempotency-Key phải có từ 1 đến 128 ký tự.")
    content_type = request.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        raise RequestError(415, "INVALID_CONTENT_TYPE", "Gửi Content-Type: application/json.")
    try:
        length = int(request.headers.get("Content-Length", "0"))
        if not 1 <= length <= maximum:
            raise ValueError
        payload = bytearray()
        async for chunk in request.stream():
            payload.extend(chunk)
            if len(payload) > maximum:
                raise ValueError
        if len(payload) != length:
            raise ValueError
        body = json.loads(payload)
        if type(body) is not dict:
            raise ValueError
    except (ValueError, UnicodeError, RecursionError):
        raise RequestError(400, "INVALID_JSON", "Body phải là một JSON object hợp lệ trong giới hạn kích thước.") from None
    return body, key


def _download(run: dict, filename: str) -> Response:
    if run["status"] != "SUCCEEDED":
        raise RequestError(404, "ARTIFACT_NOT_FOUND", "Run chưa có artifact đã công bố.")
    files = run["files"]
    if filename == "terraform.zip":
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, content in files.items():
                archive.writestr(name, content.encode())
        payload, media_type = output.getvalue(), "application/zip"
    elif filename in files:
        payload = files[filename].encode()
        media_type = ARTIFACT_MEDIA_TYPES.get(PurePosixPath(filename).suffix, "text/plain")
    else:
        raise RequestError(404, "ARTIFACT_NOT_FOUND", "Không tìm thấy artifact.")
    return Response(payload, media_type=media_type, headers={"Content-Disposition": f'attachment; filename="{filename}"'})


def create_app(
    service: RunService, *, origin: str | None = None, token: str | None = None,
    allow_same_origin: bool = True,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            yield
        finally:
            await run_in_threadpool(service.close)

    app = FastAPI(
        title="MAGI-AWS IaC API",
        version="0.1.0",
        lifespan=lifespan,
        redirect_slashes=False,
        dependencies=[Depends(HTTPBearer(auto_error=False))] if token else [],
    )
    authorization = f"Bearer {token}".encode() if token else None
    public_get_paths = {"/healthz", app.docs_url, app.redoc_url, app.openapi_url, app.swagger_ui_oauth2_redirect_url}

    @app.middleware("http")
    async def request_policy(request: Request, call_next):
        request_origin = request.headers.get("Origin")
        allowed_origin = origin if request_origin == origin else None
        same_origin = allow_same_origin and request_origin == f"{request.url.scheme}://{request.url.netloc}"
        if request.method == "OPTIONS":
            if allowed_origin:
                response = Response(status_code=204, media_type="text/plain", headers={
                    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                    "Access-Control-Allow-Headers": "Authorization, Content-Type, Idempotency-Key",
                })
            else:
                response = _error(403, "ORIGIN_NOT_ALLOWED")
        elif request.method == "GET" and request.url.path in public_get_paths:
            response = await call_next(request)
        elif request_origin and not (allowed_origin or same_origin):
            response = _error(403, "ORIGIN_NOT_ALLOWED", "Origin chưa được cấp quyền.")
        elif authorization and not hmac.compare_digest(request.headers.get("Authorization", "").encode(), authorization):
            response = _error(401, "UNAUTHORIZED", "Cần Bearer token hợp lệ.")
        else:
            from .tracing import span, incoming
            if request.method == 'POST':
                parent, session_id = incoming(request.headers)
                with span('engine.request', 'tool', session_id=session_id, parent=parent,
                          metadata={'method': request.method, 'path': request.url.path}) as observation:
                    response = await call_next(request)
                    if response.status_code >= 400:
                        observation.update(level='ERROR', status_message=f'HTTP {response.status_code}')
            else:
                response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        if allowed_origin:
            response.headers["Access-Control-Allow-Origin"] = allowed_origin
            response.headers["Vary"] = "Origin"
        return response

    @app.exception_handler(RequestError)
    async def request_error(_request: Request, error: RequestError):
        return _error(error.status, error.code, str(error))

    @app.exception_handler(RequestValidationError)
    async def route_validation_error(_request: Request, _error_details: RequestValidationError):
        return _error(404, "ROUTE_NOT_FOUND", "Không tìm thấy endpoint.")

    @app.exception_handler(HTTPException)
    async def routing_error(request: Request, error: HTTPException):
        if error.status_code == 405 and request.url.path != "/healthz":
            return _error(405, "METHOD_NOT_ALLOWED", "HTTP method không được hỗ trợ cho endpoint này.")
        if error.status_code in {404, 405}:
            return _error(404, "ROUTE_NOT_FOUND", "Không tìm thấy endpoint.")
        return await http_exception_handler(request, error)

    @app.get("/healthz")
    def health():
        return {"status": "ok"}

    @app.get('/api/v1/observability', tags=['Observability'])
    def observability():
        from .telemetry import operational_status
        return operational_status(service)

    @app.post("/api/v1/runs", status_code=202)
    async def create_run(request: Request):
        body, key = await read_submission(request)
        return await run_in_threadpool(service.create, body, key)

    @app.get('/api/v1/run-commands/{key}')
    def get_run_command(key: str):
        if not 1 <= len(key) <= 200:
            return _error(400, 'INVALID_COMMAND_KEY')
        return service.store.create_receipt(key)

    @app.get("/api/v1/runs/{run_id}")
    def get_run(run_id: RunID):
        return snapshot(service.store.get(run_id))

    @app.post("/api/v1/runs/{run_id}/answers", status_code=202)
    async def answer_run(run_id: RunID, request: Request):
        body, key = await read_submission(request)
        return await run_in_threadpool(service.answer, run_id, body, key)

    @app.get("/api/v1/runs/{run_id}/artifacts/{filename}")
    def get_artifact(run_id: RunID, filename: ArtifactName):
        return _download(service.store.get(run_id), filename)

    # Composition root: the run API and project API share storage, not business logic.
    from .projects.repository import SQLiteProjectRepository
    from .projects.routes import add_project_routes
    from .projects.service import ProjectService

    add_project_routes(app, ProjectService(SQLiteProjectRepository(service.store.path)))
    from .costs.routes import add_cost_routes
    from .costs.service import CostRepository, MonthlyCostService

    app.state.monthly_costs = MonthlyCostService(service.store, CostRepository(service.store.path))
    add_cost_routes(app, app.state.monthly_costs)
    from .knowledge import configured_knowledge
    from .knowledge.routes import add_knowledge_routes
    add_knowledge_routes(app, getattr(service.workflow, 'knowledge', None) or configured_knowledge())

    return app
