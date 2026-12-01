"""Project use cases. Storage is injected; parsing never confers validation PASS."""

from datetime import datetime, timezone
import io
import json
import zipfile

from .diagram import drawio
from .domain import ProjectError, Replacement, Revision, files_digest
from .importing import import_zip, normalize_files
from .indexing import inspect_project
from .patching import apply_replacements, source_diff, topology_diff
from .ports import ProjectRepository


class ProjectService:
    def __init__(self, repository: ProjectRepository, *, owner: str = "local"):
        self.repository = repository
        self.owner = owner

    @staticmethod
    def _revision(files: dict[str, str], previous: dict | None = None) -> Revision:
        inspection = inspect_project(files).to_dict()
        return Revision(
            number=previous["number"] + 1 if previous else 1,
            parent=previous["number"] if previous else None,
            content_hash=files_digest(files), files=files, inspection=inspection,
            diff=source_diff(previous["files"], files) if previous else "",
            topology_diff=topology_diff(previous["inspection"], inspection) if previous else {},
            created_at=datetime.now(timezone.utc).isoformat(),
        )

    def create(self, name: str, files: dict[str, str], *, key: str | None = None) -> dict:
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 160 or any(ord(c) < 32 for c in name):
            raise ProjectError("INVALID_PROJECT_NAME", "Use a project name between 1 and 160 characters.")
        revision = self._revision(normalize_files(files))
        return self.repository.create(name.strip(), revision, owner=self.owner, key=key)

    def create_zip(self, name: str, payload: bytes, *, key: str | None = None) -> dict:
        files, ignored = import_zip(payload)
        return {**self.create(name, files, key=key), "ignored_files": ignored}

    def get(self, project_id: str, revision: int | None = None) -> dict:
        return self.repository.get(project_id, owner=self.owner, revision=revision)

    def history(self, project_id: str) -> list[dict]:
        return self.repository.history(project_id, owner=self.owner)

    def revise(self, project_id: str, expected_revision: int, edits: list[Replacement], *, key: str | None = None) -> dict:
        previous = self.get(project_id, expected_revision)["revision"]
        files = apply_replacements(previous["files"], edits)
        candidate = self._revision(files, previous)
        return self.repository.append(project_id, expected_revision, candidate, owner=self.owner, key=key)

    def export(self, project_id: str, revision: int, artifact: str) -> tuple[bytes, str]:
        snapshot = self.get(project_id, revision)
        candidate = snapshot["revision"]
        inspection = candidate["inspection"]
        if artifact == "architecture.drawio":
            return drawio(inspection).encode(), "application/xml"
        if artifact == "graph.json":
            return json.dumps(inspection, ensure_ascii=False, indent=2).encode(), "application/json"
        if artifact != "draft.zip":
            raise ProjectError("ARTIFACT_NOT_FOUND", "Project artifact is unavailable.", status=404)
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path, content in candidate["files"].items():
                archive.writestr(path, content)
            archive.writestr("__magi__/graph.json", json.dumps(inspection, ensure_ascii=False, indent=2))
            archive.writestr("__magi__/architecture.drawio", drawio(inspection))
            archive.writestr("__magi__/changes.patch", candidate["diff"])
            archive.writestr("__magi__/manifest.json", json.dumps({
                "project_id": project_id, "revision": revision,
                "content_hash": candidate["content_hash"], "status": "DRAFT",
                "validation_status": "NOT_RUN", "evidence_level": inspection["evidence_level"],
            }, indent=2))
        return output.getvalue(), "application/zip"
