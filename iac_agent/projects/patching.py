"""Exact source replacements: preserve every byte outside explicitly selected text."""

import difflib

from .domain import ProjectError, Replacement
from .importing import normalize_files, source_path


def apply_replacements(files: dict[str, str], edits: list[Replacement]) -> dict[str, str]:
    if not 1 <= len(edits) <= 100:
        raise ProjectError("INVALID_CHANGESET", "Send between 1 and 100 source replacements.")
    result = dict(files)
    spans: dict[str, list[tuple[int, int, str]]] = {}
    for edit in edits:
        name = source_path(edit.file)
        if name not in files:
            raise ProjectError("SOURCE_NOT_FOUND", f"Source file is unavailable: {name}", status=404)
        if not edit.before or edit.before == edit.after:
            raise ProjectError("INVALID_CHANGESET", "Replacement text must identify an actual change.")
        source = files[name]
        if source.count(edit.before) != 1:
            raise ProjectError("AMBIGUOUS_EDIT", f"Replacement must match exactly once in {name}.", status=409)
        start = source.index(edit.before)
        end = start + len(edit.before)
        if any(start < other_end and other_start < end for other_start, other_end, _ in spans.get(name, [])):
            raise ProjectError("OVERLAPPING_EDITS", "Source replacements cannot overlap.", status=409)
        spans.setdefault(name, []).append((start, end, edit.after))
    # All spans refer to the ORIGINAL revision; earlier edits cannot change later matches.
    for name, replacements in spans.items():
        for start, end, after in sorted(replacements, reverse=True):
            result[name] = result[name][:start] + after + result[name][end:]
    return normalize_files(result)


def source_diff(before: dict[str, str], after: dict[str, str]) -> str:
    pieces = []
    for name in sorted(before.keys() | after.keys()):
        if before.get(name) == after.get(name):
            continue
        for line in difflib.unified_diff(
            before.get(name, "").splitlines(keepends=True), after.get(name, "").splitlines(keepends=True),
            fromfile=f"before/{name}", tofile=f"after/{name}",
        ):
            pieces.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return "".join(pieces)


def topology_diff(before: dict, after: dict) -> dict:
    old = {node["id"]: node for node in before["nodes"]}
    new = {node["id"]: node for node in after["nodes"]}
    edge_key = lambda edge: (edge["source"], edge["target"], edge["kind"], edge["expression"])
    old_edges = {edge_key(edge): edge for edge in before["edges"]}
    new_edges = {edge_key(edge): edge for edge in after["edges"]}
    return {
        "added": sorted(new.keys() - old.keys()), "removed": sorted(old.keys() - new.keys()),
        "changed": sorted(key for key in old.keys() & new.keys()
                          if old[key]["configuration"] != new[key]["configuration"]
                          or old[key]["symbolic"] != new[key]["symbolic"]),
        "edges_added": [new_edges[key] for key in sorted(new_edges.keys() - old_edges.keys())],
        "edges_removed": [old_edges[key] for key in sorted(old_edges.keys() - new_edges.keys())],
    }
