from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from iac_agent.evaluation.__main__ import main
from iac_agent.evaluation.runner import evaluate, load_cases
from iac_agent.workflow import Workflow


CASES = Path(__file__).resolve().parents[1] / "eval" / "smoke.json"


class EvaluationTests(unittest.TestCase):
    def test_internal_smoke_suite_and_metric_denominators(self):
        report = evaluate(load_cases(CASES), Workflow())
        self.assertEqual((12, 12, 4, 3), (report["total"], report["behavior_passed"],
                                         report["successful_generations"], report["correct_refusals"]))
        self.assertFalse(report["deployability_measured"])

    def test_grader_does_not_trust_self_reported_success(self):
        workflow = Mock(provider="fake", validation="catalog")
        workflow.run.return_value = {"status": "SUCCEEDED", "report": {"checks": [{"status": "PASS"}]},
                                     "files": {"main.tf": 'resource "aws_s3_bucket" "app" {}'}}
        case = {"id": "independent-oracle", "task": "generate", "prompt": "create an instance",
                "expected": {"status": "SUCCEEDED", "resource_types": ["aws_instance"]}}
        report = evaluate([case], workflow)
        self.assertEqual(0, report["behavior_passed"])
        self.assertNotIn("aws_instance", workflow.run.call_args.args[0])
        self.assertEqual([], workflow.run.call_args.args[1])

    def test_cli_defaults_to_fixture_without_loading_live_settings(self):
        with patch("iac_agent.evaluation.__main__.configured_workflow") as configure, redirect_stdout(io.StringIO()) as output:
            self.assertEqual(0, main(["--cases", str(CASES)]))
        configure.assert_not_called()
        self.assertEqual("fixture", json.loads(output.getvalue())["provider"])

    def test_duplicate_case_ids_are_invalid(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cases.json"
            case = {"id": "duplicate", "task": "generate", "prompt": "test", "expected": {}}
            path.write_text(json.dumps([case, case]), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_cases(path)
