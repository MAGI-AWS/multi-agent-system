"""Value objects shared by the project use cases and their adapters.

This module has no HTTP, parser, database, model, or filesystem dependencies.
"""

from dataclasses import asdict, dataclass, field
import hashlib
import json
from typing import Literal


class ProjectError(Exception):
    """An expected failure that an API or CLI can translate for the user."""

    def __init__(self, code: str, message: str, *, status: int = 400):
        super().__init__(message)
        self.code, self.status = code, status


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def files_digest(files: dict[str, str]) -> str:
    """Hash paths AND contents, independent of upload order."""
    return digest(json.dumps(files, sort_keys=True, ensure_ascii=False))


@dataclass(frozen=True)
class Diagnostic:
    code: str
    message: str
    file: str | None = None
    line: int | None = None
    severity: Literal["error", "warning"] = "error"


@dataclass(frozen=True)
class Node:
    id: str
    address: str
    kind: str
    resource_type: str | None
    name: str
    scope: str
    file: str
    line: int | None
    end_line: int | None
    configuration: dict = field(default_factory=dict)
    symbolic: bool = False


@dataclass(frozen=True)
class Edge:
    """A static reference, never a claim that network traffic can flow."""

    source: str
    target: str
    kind: Literal["reference", "depends_on"]
    expression: str


@dataclass(frozen=True)
class Inspection:
    nodes: tuple[Node, ...]
    edges: tuple[Edge, ...]
    diagnostics: tuple[Diagnostic, ...]
    root_directory: str = "."

    @property
    def parsed(self) -> bool:
        return not any(item.severity == "error" for item in self.diagnostics)

    def to_dict(self) -> dict:
        payload = asdict(self)
        return {**payload, **{key: list(payload[key]) for key in ("nodes", "edges", "diagnostics")},
                "schema_version": "magi.projects.graph.v1",
                "evidence_level": "PARSED" if self.parsed else "PARTIAL",
                "validation_status": "NOT_RUN"}


@dataclass(frozen=True)
class Replacement:
    file: str
    before: str
    after: str


@dataclass(frozen=True)
class Revision:
    number: int
    parent: int | None
    content_hash: str
    files: dict[str, str]
    inspection: dict
    diff: str
    topology_diff: dict
    created_at: str

    def to_dict(self) -> dict:
        return asdict(self)
