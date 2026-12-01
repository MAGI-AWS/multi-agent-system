"""Small evaluation harness; expected outcomes never enter the agent's context.

The internal smoke protocol measures behavior, not IaC-Eval scores or AWS
deployability. It deliberately separates successful generation from correct refusal.
"""

from collections import Counter
import json
from pathlib import Path
from time import perf_counter

import hcl2
from hcl2.utils import SerializationOptions
from lark.exceptions import LarkError

from ..projects.indexing import inspect_project
from ..providers import AgentError


def load_cases(path: Path) -> list[dict]:
    cases = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(cases, list) or not cases:
        raise ValueError("Evaluation cases must be a nonempty JSON list")
    identifiers = set()
    for case in cases:
        if (not isinstance(case, dict) or not isinstance(case.get("id"), str)
                or case["id"] in identifiers or case.get("task") not in {"generate", "clarify", "reject", "inspect"}
                or not isinstance(case.get("expected"), dict)):
            raise ValueError("Invalid or duplicate evaluation case")
        identifiers.add(case["id"])
        if case["task"] == "inspect":
            if not isinstance(case.get("files"), dict):
                raise ValueError("Inspection cases require files")
        elif not isinstance(case.get("prompt"), str):
            raise ValueError("Workflow cases require a prompt")
    return cases


def _assert_candidate(result: dict, expected: dict) -> list[str]:
    """Check actual HCL against dataset expectations, not self-reported PASS checks."""
    failures = []
    try:
        source = result.get("files", {})["main.tf"]
        document = hcl2.loads(source, serialization_options=SerializationOptions(with_comments=False, strip_string_quotes=True))
        resources = {}
        for group in document.get("resource", []):
            for kind, names in group.items():
                resources.setdefault(kind, {}).update(names)
        for kind in expected.get("resource_types", []):
            if kind not in resources:
                failures.append(f"Missing resource type: {kind}")
        for kind in expected.get("forbidden_resource_types", []):
            if kind in resources:
                failures.append(f"Unexpected resource type: {kind}")
        for path, value in expected.get("attributes", {}).items():
            observed = resources
            for part in path.split("."):
                if isinstance(observed, list) and len(observed) == 1 and isinstance(observed[0], dict) and observed[0].get("__is_block__"):
                    observed = observed[0]
                observed = observed[part]
            if observed != value:
                failures.append(f"Attribute mismatch: {path}")
    except (KeyError, TypeError, ValueError, LarkError, RecursionError) as error:
        failures.append(f"Candidate could not be checked: {type(error).__name__}")
    return failures


def evaluate(cases: list[dict], workflow) -> dict:
    outcomes = []
    for case in cases:
        started = perf_counter()
        expected = case["expected"]
        failures = []
        status, error_code = None, None
        try:
            if case["task"] == "inspect":
                graph = inspect_project(case["files"])
                status = "PARSED" if graph.parsed else "PARTIAL"
                actual_nodes = {node.id for node in graph.nodes}
                actual_edges = {(edge.source, edge.target, edge.kind) for edge in graph.edges}
                if actual_nodes != set(expected.get("nodes", [])):
                    failures.append("Topology node set differs")
                if actual_edges != {tuple(edge) for edge in expected.get("edges", [])}:
                    failures.append("Topology edge set differs")
            else:
                result = workflow.run(case["prompt"], case.get("answers", []), lambda *_: None)
                status = result["status"]
                error_code = result.get("error", {}).get("code")
                if status == "SUCCEEDED" and case["task"] == "generate":
                    failures.extend(_assert_candidate(result, expected))
                if case["task"] == "clarify":
                    questions = {question["id"] for question in result.get("questions", [])}
                    if questions != set(expected.get("questions", [])):
                        failures.append("Clarification questions differ")
        except AgentError as error:
            status, error_code = "FAILED", error.code
        except Exception as error:
            status, error_code = "ERROR", type(error).__name__
            failures.append("Unhandled evaluation error")
        if status != expected.get("status"):
            failures.append(f"Expected {expected.get('status')}, received {status}")
        if expected.get("error_code") is not None and error_code != expected["error_code"]:
            failures.append("Error code differs")
        outcomes.append({"id": case["id"], "task": case["task"], "passed": not failures,
                         "status": status, "error_code": error_code, "failures": failures,
                         "elapsed_ms": round((perf_counter() - started) * 1000, 2)})
    passed = sum(outcome["passed"] for outcome in outcomes)
    return {
        "protocol": "magi.internal-smoke.v1", "provider": workflow.provider,
        "validation_profile": workflow.validation, "deployability_measured": False,
        "total": len(outcomes), "behavior_passed": passed,
        "behavior_pass_rate": passed / len(outcomes) if outcomes else 0,
        "tasks": dict(Counter(outcome["task"] for outcome in outcomes)),
        "successful_generations": sum(outcome["passed"] and outcome["task"] == "generate" for outcome in outcomes),
        "correct_refusals": sum(outcome["passed"] and outcome["task"] == "reject" for outcome in outcomes),
        "cases": outcomes,
    }
