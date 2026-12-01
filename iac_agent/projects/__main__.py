"""Inspect a local Terraform file, folder, or ZIP and save a draft revision."""

import argparse
import json
from pathlib import Path

from .domain import ProjectError
from .importing import import_path
from .repository import SQLiteProjectRepository
from .service import ProjectService


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--name", help="Project name; defaults to the source filename")
    parser.add_argument("--db", type=Path, default=Path(".iac-agent/runs.sqlite"))
    parser.add_argument("--out", type=Path, help="Export inspection artifacts into a NEW directory")
    args = parser.parse_args(argv)
    if args.out is not None and (args.out.exists() or args.out.is_symlink()):
        parser.error("Output directory already exists")
    try:
        files = import_path(args.source)
        service = ProjectService(SQLiteProjectRepository(args.db))
        project = service.create(args.name or args.source.name, files)
        revision = project["revision"]
        inspection = revision["inspection"]
        if args.out is not None:
            args.out.mkdir(parents=True, exist_ok=False)
            for artifact in ("architecture.drawio", "graph.json", "draft.zip"):
                payload, _ = service.export(project["project_id"], revision["number"], artifact)
                (args.out / artifact).write_bytes(payload)
    except (OSError, UnicodeError, ProjectError) as error:
        parser.error(str(error))
    print(json.dumps({
        "project_id": project["project_id"], "revision": revision["number"],
        "content_hash": revision["content_hash"], "evidence_level": inspection["evidence_level"],
        "validation_status": inspection["validation_status"], "nodes": len(inspection["nodes"]),
        "edges": len(inspection["edges"]), "diagnostics": inspection["diagnostics"],
        "output_directory": str(args.out) if args.out else None,
    }, ensure_ascii=False, indent=2))
    return int(inspection["evidence_level"] != "PARSED")


if __name__ == "__main__":
    raise SystemExit(main())
