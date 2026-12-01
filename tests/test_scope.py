"""The engine itself must never turn unsupported multi-region requests into single-region output."""

import unittest
from unittest.mock import Mock
from iac_agent.providers import AgentError
from iac_agent.workflow import Workflow


class ScopeTests(unittest.TestCase):
    def test_multi_region_scope_is_rejected_before_fixture_or_model_intake(self):
        for model in [None, Mock()]:
            for request in [
                "Create multi-region AWS infrastructure with EKS and Aurora.",
                "Regions: ap-southeast-1 and eu-central-1. Create private S3 buckets.",
                "Create private S3 in Singapore and Frankfurt.",
                "Deploy 4 VPCs per Region and inter-region peering.",
            ]:
                with self.assertRaises(AgentError) as failure:
                    Workflow(model=model).run(request, [], lambda *_: None)
                self.assertEqual("UNSUPPORTED_SCOPE", failure.exception.code)
            if model:
                model.generate.assert_not_called()

    def test_single_region_template_still_publishes(self):
        result = Workflow().run(
            "Create a private S3 bucket with versioning in Singapore.",
            [],
            lambda *_: None,
        )
        self.assertEqual("SUCCEEDED", result["status"])
