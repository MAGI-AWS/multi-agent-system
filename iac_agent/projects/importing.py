"""Bounded in-memory imports. Archives are inspected, never extracted to disk."""

import io
import os
from pathlib import Path, PurePosixPath
import re
import stat
import zipfile

from .domain import ProjectError


MAX_FILES = 100
MAX_FILE_BYTES = 512_000
MAX_TOTAL_BYTES = 4_000_000
MAX_ARCHIVE_BYTES = 5_000_000
MAX_ARCHIVE_ENTRIES = 1000
IGNORED_DIRECTORIES = {".terraform", ".git", "node_modules", ".venv", "__pycache__"}


def source_path(value: str) -> str:
    if (not isinstance(value, str) or not value or len(value) > 240
            or "\\" in value or any(ord(char) < 32 for char in value)
            or re.match(r"^[A-Za-z]:", value)):
        raise ProjectError("INVALID_SOURCE_PATH", "Use a relative Terraform source path.")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in value.split("/")):
        raise ProjectError("INVALID_SOURCE_PATH", "Source paths cannot traverse directories.")
    if any(part in IGNORED_DIRECTORIES or part.startswith(".") for part in path.parts):
        raise ProjectError("EXCLUDED_SOURCE", "Hidden and generated directories cannot be imported.")
    if not (value.endswith(".tf") or value.endswith(".tf.json")):
        raise ProjectError("INVALID_SOURCE_TYPE", "Import .tf or .tf.json source files.")
    return path.as_posix()


def normalize_files(files: dict[str, str]) -> dict[str, str]:
    if not isinstance(files, dict) or not 1 <= len(files) <= MAX_FILES:
        raise ProjectError("SOURCE_LIMIT", f"Import between 1 and {MAX_FILES} Terraform files.")
    result = {}
    total = 0
    for name, content in files.items():
        name = source_path(name)
        if not isinstance(content, str) or "\0" in content:
            raise ProjectError("INVALID_SOURCE", "Source files must be UTF-8 text without NUL bytes.")
        try:
            size = len(content.encode("utf-8"))
        except UnicodeError:
            raise ProjectError("INVALID_SOURCE", "Source files must contain valid UTF-8 text.") from None
        total += size
        if size > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES:
            raise ProjectError("SOURCE_LIMIT", "Terraform sources exceed the import size limit.", status=413)
        result[name] = content
    return dict(sorted(result.items()))


def import_zip(payload: bytes) -> tuple[dict[str, str], list[str]]:
    if len(payload) > MAX_ARCHIVE_BYTES:
        raise ProjectError("SOURCE_LIMIT", "ZIP exceeds the upload size limit.", status=413)
    files, ignored = {}, []
    total = 0
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_ARCHIVE_ENTRIES:
                raise ProjectError("SOURCE_LIMIT", "ZIP contains too many entries.", status=413)
            for entry in entries:
                name = entry.filename
                # Validate traversal even on an entry that would otherwise be ignored.
                path = PurePosixPath(name)
                parts = name.rstrip("/").split("/")
                if (path.is_absolute() or "\\" in name or ".." in parts
                        or re.match(r"^[A-Za-z]:", name) or any(ord(c) < 32 for c in name)):
                    raise ProjectError("INVALID_SOURCE_PATH", "ZIP contains an unsafe path.")
                mode = entry.external_attr >> 16
                if stat.S_ISLNK(mode):
                    raise ProjectError("INVALID_ARCHIVE", "ZIP symbolic links are not supported.")
                if entry.is_dir():
                    continue
                if (any(part.startswith(".") or part in IGNORED_DIRECTORIES for part in parts)
                        or not name.endswith((".tf", ".tf.json"))):
                    ignored.append(name)
                    continue
                name = source_path(name)
                if name in files:
                    raise ProjectError("DUPLICATE_SOURCE", "ZIP contains duplicate source paths.")
                total += entry.file_size
                if (entry.file_size > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES
                        or len(files) >= MAX_FILES):
                    raise ProjectError("SOURCE_LIMIT", "ZIP sources exceed import limits.", status=413)
                with archive.open(entry) as stream:
                    content = stream.read(MAX_FILE_BYTES + 1)
                if len(content) > MAX_FILE_BYTES:
                    raise ProjectError("SOURCE_LIMIT", "ZIP source exceeds the size limit.", status=413)
                files[name] = content.decode("utf-8-sig")
    except (zipfile.BadZipFile, UnicodeError, RuntimeError, NotImplementedError, EOFError, OSError):
        raise ProjectError("INVALID_ARCHIVE", "Use a valid ZIP containing UTF-8 Terraform sources.") from None
    return normalize_files(files), ignored


def import_path(path: Path) -> dict[str, str]:
    """Local CLI adapter. Prune generated directories before walking them."""
    if path.is_symlink():
        raise ProjectError("INVALID_SOURCE_PATH", "Source paths cannot be symbolic links.")
    if path.is_file():
        if path.stat().st_size > MAX_ARCHIVE_BYTES:
            raise ProjectError("SOURCE_LIMIT", "Input exceeds the upload size limit.", status=413)
        if path.suffix.lower() == ".zip":
            return import_zip(path.read_bytes())[0]
        return normalize_files({path.name: path.read_bytes().decode("utf-8-sig")})
    if not path.is_dir():
        raise ProjectError("SOURCE_NOT_FOUND", "Source file or directory is unavailable.", status=404)
    files = {}
    total = 0
    for directory, folders, filenames in os.walk(path, followlinks=False):
        folders[:] = [name for name in folders if not name.startswith(".") and name not in IGNORED_DIRECTORIES]
        for name in sorted(filenames):
            if not name.endswith((".tf", ".tf.json")) or name.startswith("."):
                continue
            file = Path(directory) / name
            if file.is_symlink():
                raise ProjectError("INVALID_SOURCE_PATH", "Source files cannot be symbolic links.")
            size = file.stat().st_size
            total += size
            if size > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES or len(files) >= MAX_FILES:
                raise ProjectError("SOURCE_LIMIT", "Directory sources exceed import limits.", status=413)
            files[file.relative_to(path).as_posix()] = file.read_bytes().decode("utf-8-sig")
    return normalize_files(files)
