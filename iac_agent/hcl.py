"""Write and read the native Terraform syntax used by the catalog."""

import json
import re

import hcl2
from hcl2.utils import SerializationOptions


NESTED_BLOCKS = {
    "required_providers", "metadata_options", "root_block_device", "rule",
    "apply_server_side_encryption_by_default", "versioning_configuration",
}
REFERENCE = re.compile(r"\$\{([a-zA-Z0-9_.]+)\}")
PARSE_OPTIONS = SerializationOptions(with_comments=False, strip_string_quotes=True)


def _expression(value):
    if isinstance(value, list):
        return "[" + ", ".join(_expression(item) for item in value) + "]"
    if isinstance(value, str):
        if match := REFERENCE.fullmatch(value):
            return match[1]
        value = value.replace("${", "$${").replace("%{", "%%{")
    return json.dumps(value, ensure_ascii=False)


def _body(fields, depth):
    indent = "  " * depth
    lines = []
    attributes = []

    def flush_attributes():
        if attributes:
            width = max(len(key) for key, _ in attributes)
            lines.extend(f"{indent}{key:<{width}} = {value}" for key, value in attributes)
            attributes.clear()

    for key, value in fields.items():
        if isinstance(value, dict):
            flush_attributes()
            opener = f"{key} {{" if key in NESTED_BLOCKS else f"{key} = {{"
            lines.extend([indent + opener, *_body(value, depth + 1), indent + "}"])
        else:
            attributes.append((key, _expression(value)))
    flush_attributes()
    return lines


def render_hcl(document):
    blocks = []

    def add(kind, fields, *labels):
        header = " ".join((kind, *(json.dumps(label) for label in labels)))
        blocks.append("\n".join([header + " {", *_body(fields, 1), "}"]))

    add("terraform", document["terraform"])
    for name, fields in document["provider"].items():
        add("provider", fields, name)
    for name, fields in document.get("variable", {}).items():
        add("variable", fields, name)
    for kind, sources in document.get("data", {}).items():
        for name, fields in sources.items():
            add("data", fields, kind, name)
    for kind, resources in document["resource"].items():
        for name, fields in resources.items():
            add("resource", fields, kind, name)
    for name, fields in document.get("output", {}).items():
        add("output", fields, name)
    return "\n\n".join(blocks) + "\n"


def _block(fields):
    if fields.get("__is_block__") is not True:
        raise ValueError("Expected an HCL block")
    return {key: _single_block(value) if key in NESTED_BLOCKS else value
            for key, value in fields.items() if key != "__is_block__"}


def _single_block(blocks):
    if not isinstance(blocks, list) or len(blocks) != 1:
        raise ValueError("Expected exactly one HCL block")
    return _block(blocks[0])


def _labeled_blocks(blocks):
    merged = {}
    for block in blocks:
        if merged.keys() & block.keys():
            raise ValueError("Duplicate HCL block label")
        merged.update(block)
    return merged


def load_hcl(candidate):
    parsed = hcl2.loads(candidate, serialization_options=PARSE_OPTIONS)
    document = dict(parsed)
    document["terraform"] = _single_block(parsed["terraform"])
    for kind in ("provider", "variable", "output"):
        if kind in parsed:
            document[kind] = {label: _block(fields)
                              for label, fields in _labeled_blocks(parsed[kind]).items()}
    for block_kind in ("resource", "data"):
        resources = {}
        for block in parsed.get(block_kind, []):
            for kind, names in block.items():
                group = resources.setdefault(kind, {})
                if group.keys() & names.keys():
                    raise ValueError("Duplicate resource name")
                group.update((name, _block(fields)) for name, fields in names.items())
        if resources or block_kind == "resource":
            document[block_kind] = resources
    return document
