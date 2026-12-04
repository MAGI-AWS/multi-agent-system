"""Website assistance preserves intent and produces a real, explicitly un-deployed server."""

import json
import unittest
from unittest.mock import Mock

from iac_agent.hcl import load_hcl
from iac_agent.providers import AgentError
from iac_agent.websites.intake import fixture, parse, requested, resolve, question
from iac_agent.websites.terraform import render, verify
from iac_agent.workflow import Workflow


REQUEST = 'gio toi muon co 1 cai server de chay cai website cua toi'
FACTS = {'application': 'Node.js company website', 'region': 'ap-southeast-1', 'size': 'balanced', 'delivery': 'prepare'}


def answers(mode='prepare'):
    return [{'question_id': key, 'value': value} for key, value in [
        ('website_application', FACTS['application']), ('website_region', 'Singapore'),
        ('website_size', 'Cân bằng (t3.small)'), ('website_delivery', mode)]]


class WebsiteTests(unittest.TestCase):
    def test_undecided_static_or_server_request_cannot_select_a_server_in_the_engine(self):
        model = Mock()
        with self.assertRaises(AgentError) as error:
            Workflow(model=model).run('Host a website in Singapore. I have not decided whether it will be static files or a running server.',
                                      [], lambda *_: None)
        self.assertEqual('UNSUPPORTED_REQUIREMENT', error.exception.code)
        model.generate.assert_not_called()

    def test_static_hosting_never_uses_the_server_template_or_a_model_call(self):
        for request in (
            'giờ tôi muốn hosting một cái landing page toàn file tĩnh muốn tối ưu chi phí nhất thì làm như thé nào',
            'đó tôi muốn hạ tầng để gen một cái website tĩnh đó',
            'Host a static website in Singapore, no EC2.',
        ):
            for model in (None, Mock()):
                with self.subTest(request=request, model=bool(model)), self.assertRaises(AgentError) as error:
                    Workflow(model=model).run(request, answers(), lambda *_: None)
                self.assertEqual('UNSUPPORTED_REQUIREMENT', error.exception.code)
                if model:
                    model.generate.assert_not_called()

    def test_static_answer_cannot_be_replaced_by_earlier_server_size_choices(self):
        values = answers() + [{'question_id': 'website_application', 'value': 'static website built with Vite React'}]
        with self.assertRaises(AgentError) as error:
            Workflow().run(REQUEST, values, lambda *_: None)
        self.assertEqual('UNSUPPORTED_REQUIREMENT', error.exception.code)

    def test_static_file_storage_is_still_a_supported_private_bucket(self):
        result = Workflow().run('Create private S3 in Singapore to store static files.', [], lambda *_: None)
        self.assertEqual('SUCCEEDED', result['status'])
        self.assertNotIn('aws_instance', load_hcl(result['files']['main.tf'])['resource'])

    def test_selection_cards_only_contain_catalog_facts_without_changing_values(self):
        for vi in [False, True]:
            region = question('website_region', vi)
            self.assertEqual(['Singapore', 'Tokyo', 'Frankfurt'], [o['value'] for o in region['options']])
            self.assertIn('ap-southeast-1', region['options'][0]['description'])
            size = question('website_size', vi)
            for option, memory in zip(size['options'], [1, 2, 4]):
                self.assertIn(f'{memory} GiB', option['description'])
                self.assertIn('2 vCPU', option['description'])
            self.assertNotIn('2.000', size['reason'])
            self.assertNotIn('2,000', size['reason'])
            self.assertNotIn('Next.js', size['reason'])
            self.assertEqual('2 vCPU · 4 GiB RAM', size['options'][-1]['description'])

    def test_exact_reported_prompt_routes_to_website_assistance(self):
        self.assertTrue(requested(REQUEST, []))
        for text in ('I want a server to run my website', 'Triển khai website của tôi', 'Create a web site for my company'):
            self.assertTrue(requested(text, []))
        self.assertFalse(requested('Create private S3 for website backups in Singapore', []))
        result = Workflow().run(REQUEST, [], lambda *_: None)
        self.assertEqual('WAITING_FOR_INPUT', result['status'])
        self.assertEqual('website_application', result['questions'][0]['id'])
        self.assertIn('Website của bạn', result['questions'][0]['prompt'])
        self.assertNotIn('files', result)

    def test_each_answer_continues_without_repeating_resolved_questions(self):
        expected = ['website_application', 'website_region', 'website_size', 'website_delivery']
        for index, topic in enumerate(expected):
            result = Workflow().run(REQUEST, answers()[:index], lambda *_: None)
            self.assertEqual(topic, result['questions'][0]['id'])
        result = Workflow().run(REQUEST, answers(), lambda *_: None)
        self.assertEqual('SUCCEEDED', result['status'])
        document = load_hcl(result['files']['main.tf'])
        self.assertEqual('t3.small', document['resource']['aws_instance']['app']['instance_type'])
        self.assertTrue(document['resource']['aws_instance']['app']['associate_public_ip_address'])
        self.assertEqual('0.0.0.0/0', document['resource']['aws_route']['internet']['destination_cidr_block'])
        self.assertIn('YOUR WEBSITE CODE IS NOT INSTALLED', result['files']['README.md'])
        graph = json.loads(result['files']['graph.json'])
        self.assertIn('aws_internet_gateway.app', {node['id'] for node in graph['nodes']})
        self.assertIn('Public subnet', result['files']['architecture.drawio'])
        self.assertEqual(result['report']['candidate_sha256'], graph['candidate_sha256'])

    def test_excluded_website_hosting_does_not_route_private_s3_to_public_ec2(self):
        for request in (
            'Create private S3 in Tokyo. Do not enable static website hosting.',
            'Tạo S3 private ở Tokyo, không có website tĩnh hay quyền public.',
            'Create S3 without website hosting.',
        ):
            self.assertFalse(requested(request, []))
        self.assertTrue(requested('Create a Node.js website, no SSH access.', []))

    def test_live_model_gets_website_schema_instead_of_isolated_catalog(self):
        model = Mock()
        model.name = 'test-provider'
        model.generate.return_value = {'facts': FACTS, 'additional_requirements': []}
        result = Workflow(model=model).run(REQUEST, [], lambda *_: None)
        self.assertEqual('SUCCEEDED', result['status'])
        self.assertEqual(1, model.generate.call_count)
        self.assertIn('website-hosting', model.generate.call_args.args[0])

    def test_extra_requirements_are_kept_and_require_an_explicit_scope_choice(self):
        self.assertIn('database', fixture('Triển khai website EC2 ALB RDS ở Singapore.', [])['additional_requirements'])
        spec, pending = resolve(FACTS, ['PostgreSQL database'], True)
        self.assertIsNone(spec)
        self.assertEqual('website_scope', pending['id'])
        spec, pending = resolve(FACTS | {'server_first': True}, ['PostgreSQL database'], True)
        self.assertIsNone(pending)
        self.assertEqual(['PostgreSQL database'], spec['deferred_requirements'])

    def test_model_cannot_replace_missing_application_with_an_unasked_unknown_choice(self):
        model = Mock()
        model.name = 'test-provider'
        model.generate.return_value = {'facts': {'application': 'not identified yet'}, 'additional_requirements': []}
        workflow = Workflow(model=model)
        result = workflow.run(REQUEST, [], lambda *_: None)
        self.assertEqual('website_application', result['questions'][0]['id'])
        result = workflow.run(REQUEST, [{'question_id': 'website_application', 'value': 'Tôi chưa biết công nghệ.'}], lambda *_: None)
        self.assertEqual('website_region', result['questions'][0]['id'])

    def test_docker_requires_real_image_and_port_and_cannot_inject_shell(self):
        facts = FACTS | {'delivery': 'container'}
        self.assertEqual('website_image', resolve(facts, [], True)[1]['id'])
        self.assertEqual('website_image', resolve(facts | {'image': 'nginx; curl example.com'}, [], True)[1]['id'])
        self.assertEqual('website_port', resolve(facts | {'image': 'nginx:stable'}, [], True)[1]['id'])
        spec, _ = resolve(facts | {'image': 'nginx:stable', 'port': 80}, [], True)
        source = render(spec)
        self.assertIn('docker run -d --restart unless-stopped --name website -p 80:80 nginx:stable', source)
        _, checks = verify(source, spec)
        self.assertTrue(all(check['status'] == 'PASS' for check in checks))

    def test_independent_checks_reject_open_ssh_or_missing_gateway(self):
        spec, _ = resolve(FACTS, [], True)
        source = render(spec)
        broken = source.replace('"from_port": 80', '"from_port": 22')
        self.assertNotEqual(source, broken)
        _, checks = verify(broken, spec)
        self.assertEqual('FAIL', next(c['status'] for c in checks if c['id'] == 'web.http_only'))
        broken = source.replace('gateway_id             = aws_internet_gateway.app.id', 'gateway_id             = "wrong"')
        if broken == source:
            broken = source.replace('aws_internet_gateway.app.id', '"wrong"')
        _, checks = verify(broken, spec)
        self.assertEqual('FAIL', next(c['status'] for c in checks if c['id'] == 'web.network'))

    def test_terraform_gate_blocks_export_and_frozen_requirements_resume(self):
        observed = {}
        first = Workflow().run(REQUEST, answers(), lambda stage, values=None: observed.update(values or {}))
        self.assertEqual('SUCCEEDED', first['status'])
        replay = Workflow().run(REQUEST, [], lambda *_: None, frozen=observed['requirements'])
        self.assertEqual(first['files']['main.tf'], replay['files']['main.tf'])
        blocked = Workflow(validation='terraform').run(REQUEST, answers(), lambda *_: None)
        self.assertEqual('FAILED', blocked['status'])
        self.assertNotIn('files', blocked)

    def test_invalid_schema_and_secrets_do_not_reach_a_model(self):
        with self.assertRaises(AgentError):
            parse({'facts': {'port': True}, 'additional_requirements': []})
        model = Mock()
        with self.assertRaises(AgentError):
            Workflow(model=model).run(REQUEST + ' GEMINI_API_KEY=example-secret-value', [], lambda *_: None)
        model.generate.assert_not_called()
