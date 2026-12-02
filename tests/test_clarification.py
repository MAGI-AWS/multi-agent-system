"""Question wording uses the model; domain identity and evidence remain unchanged."""

import copy
import unittest
from unittest.mock import Mock

from iac_agent.clarification import clarify, parse
from iac_agent.providers import AgentError
from iac_agent.workflow import Workflow


class ClarificationTests(unittest.TestCase):
    def test_live_workflow_passes_actual_request_answers_and_catalog_to_wording(self):
        model = Mock(name='model')
        model.name = 'test-provider'
        model.generate.side_effect = [
            {'facts': {'application': 'Python reporting portal', 'region': 'eu-central-1'},
             'additional_requirements': []},
            {'prompt': 'Which initial server would you like for the reporting portal?',
             'reason': 'The reporting workload needs measurement before capacity can be established.'},
        ]
        request = 'Create a website server for a Python reporting portal with a European audience.'
        answers = [{'question_id': 'website_region', 'value': 'Frankfurt'}]
        result = Workflow(model=model).run(request, answers, lambda *_: None)
        pending = result['questions'][0]
        self.assertEqual('website_size', pending['id'])
        self.assertEqual('model', pending['presentation_source'])
        self.assertIn('reporting portal', pending['prompt'])
        context = model.generate.call_args.args[1]
        self.assertEqual(request, context['request'])
        self.assertEqual(answers, context['answers'])
        self.assertEqual('eu-central-1', context['evidence']['facts']['region'])
        self.assertEqual(context['pending_question']['options'], pending['options'])
        self.assertEqual('2 vCPU · 4 GiB RAM', pending['options'][-1]['description'])
        self.assertNotIn('Next.js', str(context))
        self.assertEqual(2, model.generate.call_count)

    def test_generic_catalog_questions_also_use_contextual_wording(self):
        model = Mock()
        model.name = 'test-provider'
        model.generate.side_effect = [
            {'facts': {'s3': True, 'versioning': True}, 'unsupported': []},
            {'prompt': 'Where should the versioned archive be stored?',
             'reason': 'Select the AWS region that meets your data location requirements.'},
        ]
        result = Workflow(model=model).run('Create a private S3 archive with versioning.', [], lambda *_: None)
        self.assertEqual('model', result['questions'][0]['presentation_source'])
        self.assertIn('versioned archive', result['questions'][0]['prompt'])
        self.assertEqual('region', result['questions'][0]['id'])

    def test_failure_is_explicit_and_cannot_change_question_identity_or_options(self):
        question = {'id': 'region', 'prompt': 'Where?', 'reason': 'Choose a region.',
                    'options': [{'value': 'Tokyo', 'label': 'Tokyo'}]}
        original = copy.deepcopy(question)
        def generate(_prompt, _context, validate):
            return validate({'prompt': 'Changed', 'reason': 'Choose another option',
                             'options': [{'value': 'invented'}]})
        result = clarify(question, generate=generate, request='Plan storage.', answers=[])
        self.assertEqual({**original, 'presentation_source': 'fallback'}, result)
        self.assertEqual(original, question)
        fixture = clarify(question, request='Plan storage.', answers=[])
        self.assertEqual('fixture', fixture['presentation_source'])
        for value in [{'prompt': '', 'reason': 'x'}, {'prompt': 'x', 'reason': 'y' * 2401}]:
            with self.subTest(value=value), self.assertRaises(AgentError):
                parse(value)
