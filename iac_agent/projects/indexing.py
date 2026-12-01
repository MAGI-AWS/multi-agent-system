"""Build a symbolic, source-backed index without evaluating Terraform expressions.

HCL traversal nodes distinguish references from ordinary strings containing an
address. Module source directories are definitions, not deployed module instances.
"""

import json
import os.path
from pathlib import PurePosixPath
import re

import hcl2
from hcl2.utils import SerializationOptions
from lark import Tree
from lark.exceptions import LarkError

from .domain import Diagnostic, Edge, Inspection, Node


OPTIONS = SerializationOptions(with_comments=False, strip_string_quotes=True)
ADDRESS = re.compile(r"^(?:data\.[\w-]+\.[\w-]+|(?:module|var|local)\.[\w-]+|[\w-]+\.[\w-]+)")
BUILTINS = {"each", "count", "path", "terraform", "self"}
MAX_NODES = 2000
LABEL = re.compile(r"^[^\W\d][\w-]*$", re.UNICODE)


def _clean(value):
    if isinstance(value, dict):
        return {key: _clean(item) for key, item in value.items() if key not in {"__is_block__", "__comments__"}}
    if isinstance(value, list):
        return [_clean(item) for item in value]
    return value


def _identifier(tree: Tree) -> str:
    return str(tree.children[0])


def _hcl_references(tree: Tree, source: str, explicit=False):
    if tree.data == "attribute":
        explicit = _identifier(tree.children[0]) == "depends_on"
    if tree.data == "get_attr_expr_term":
        expression = source[tree.meta.start_pos:tree.meta.end_pos]
        match = ADDRESS.match(expression)
        if match:
            yield match[0], "depends_on" if explicit else "reference"
    for child in tree.children:
        if isinstance(child, Tree):
            yield from _hcl_references(child, source, explicit)


def _json_references(value, explicit=False):
    if isinstance(value, dict):
        for key, item in value.items():
            yield from _json_references(item, key == "depends_on")
    elif isinstance(value, list):
        for item in value:
            yield from _json_references(item, explicit)
    elif isinstance(value, str):
        expressions = [value] if explicit else re.findall(r"(?<!\$)\$\{(.*?)\}", value, re.DOTALL)
        for expression in expressions:
            # Ignore quoted literals within an expression, e.g. format("aws_vpc.fake", ...).
            expression = re.sub(r'"(?:\\.|[^"\\])*"', '""', expression)
            for match in re.finditer(r"\b(?:data\.[\w-]+\.[\w-]+|(?:module|var|local)\.[\w-]+|[\w-]+\.[\w-]+)", expression):
                yield match[0], "depends_on" if explicit else "reference"


def _json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _json_declarations(document):
    if not isinstance(document, dict):
        raise ValueError("Terraform JSON must be an object")
    for kind in ("resource", "data", "module", "variable", "output", "locals"):
        group = document.get(kind, {})
        if not isinstance(group, dict):
            raise ValueError("Terraform JSON declaration must be an object")
        if kind in {"resource", "data"}:
            for resource_type, names in group.items():
                if not isinstance(names, dict):
                    raise ValueError("Terraform JSON labels must be objects")
                for name, configuration in names.items():
                    yield kind, [resource_type, name], configuration, None, None, None
        else:
            for name, configuration in group.items():
                config = {"value": configuration} if kind == "locals" else configuration
                yield kind, [name], config, None, None, None


def _hcl_declarations(source):
    tree = hcl2.parses(source).to_lark()
    for block in tree.children[0].children:
        if not isinstance(block, Tree) or block.data != "block":
            continue
        kind = _identifier(block.children[0])
        if kind not in {"resource", "data", "module", "variable", "output", "locals"}:
            continue
        labels = [json.loads(source[item.meta.start_pos:item.meta.end_pos])
                  for item in block.children if isinstance(item, Tree) and item.data == "string"]
        text = source[block.meta.start_pos:block.meta.end_pos]
        parsed = hcl2.loads(text, serialization_options=OPTIONS)[kind][0]
        if kind == "locals":
            body = next(child for child in block.children if isinstance(child, Tree) and child.data == "body")
            for attribute in body.children:
                if isinstance(attribute, Tree) and attribute.data == "attribute":
                    name = _identifier(attribute.children[0])
                    yield kind, [name], {"value": parsed[name]}, attribute, attribute.meta.line, attribute.meta.end_line
        else:
            configuration = parsed
            for label in labels:
                configuration = configuration[label]
            yield kind, labels, configuration, block, block.meta.line, block.meta.end_line


def inspect_project(files: dict[str, str]) -> Inspection:
    nodes: dict[str, Node] = {}
    references: dict[str, set[tuple[str, str]]] = {}
    diagnostics = []
    root = PurePosixPath(os.path.commonpath([str(PurePosixPath(name).parent) for name in files]))
    for filename, source in sorted(files.items()):
        directory = PurePosixPath(filename).parent
        relative = directory.relative_to(root).as_posix()
        scope = "root" if relative == "." else relative
        try:
            declarations = (_json_declarations(json.loads(source, object_pairs_hook=_json_object))
                            if filename.endswith(".tf.json") else _hcl_declarations(source))
            for kind, labels, config, tree, line, end_line in declarations:
                if any(not isinstance(label, str) or not LABEL.fullmatch(label) for label in labels):
                    raise ValueError("Invalid Terraform declaration label")
                if not isinstance(config, dict):
                    raise ValueError("Declaration body must be an object")
                config = _clean(config)
                if kind in {"resource", "data"}:
                    if len(labels) != 2:
                        raise ValueError("Resource requires type and name")
                    resource_type, name = labels
                    address = f"{resource_type}.{name}" if kind == "resource" else f"data.{resource_type}.{name}"
                else:
                    if len(labels) != 1:
                        raise ValueError("Declaration requires one name")
                    resource_type, name = None, labels[0]
                    prefix = {"variable": "var", "locals": "local"}.get(kind, kind)
                    address = f"{prefix}.{name}"
                identifier = address if scope == "root" else f"{scope}::{address}"
                if identifier in nodes:
                    diagnostics.append(Diagnostic("DUPLICATE_ADDRESS", f"Duplicate declaration: {address}", filename, line))
                    continue
                if len(nodes) >= MAX_NODES:
                    raise ValueError("Project exceeds the topology node limit")
                symbolic = scope != "root" or kind == "module" or "count" in config or "for_each" in config
                nodes[identifier] = Node(identifier, address, kind, resource_type, name, scope,
                                         filename, line, end_line, config, symbolic)
                references[identifier] = set(_hcl_references(tree, source) if tree is not None else _json_references(config))
                if kind == "module":
                    diagnostics.append(Diagnostic("MODULE_SYMBOLIC", f"Module {address} is shown without expanding instances or outputs.",
                                                  filename, line, "warning"))
        except (LarkError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            # Do not echo source or parser exception text: it may contain embedded credentials.
            diagnostics.append(Diagnostic("SOURCE_PARSE_ERROR", "Cannot completely index this Terraform source.",
                                          filename, getattr(error, "line", None)))

    edges = set()
    for identifier, refs in references.items():
        node = nodes[identifier]
        for address, kind in sorted(refs):
            if address.split(".")[0] in BUILTINS:
                continue
            target = address if node.scope == "root" else f"{node.scope}::{address}"
            if target in nodes:
                edges.add(Edge(identifier, target, kind, address))
            else:
                diagnostics.append(Diagnostic("UNRESOLVED_REFERENCE", f"Unresolved symbolic reference: {address}",
                                              node.file, node.line, "warning"))
    return Inspection(tuple(nodes[key] for key in sorted(nodes)),
                      tuple(sorted(edges, key=lambda edge: (edge.source, edge.target, edge.kind, edge.expression))),
                      tuple(diagnostics), root.as_posix())
