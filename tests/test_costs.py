"""Monthly scenarios, AWS billing dimensions, response validation and persistence."""

import json
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from iac_agent.costs.aws import AWSCalculator, PricingError, estimate_configured
from iac_agent.costs.planning import DEFAULT_USAGE, plan_cost, validate_usage
from iac_agent.costs.service import CostRepository, MonthlyCostService
from iac_agent.hcl import load_hcl
from iac_agent.service import RequestError
from iac_agent.workflow import Workflow


def generated():
    return Workflow().run('Tạo EC2 cô lập và S3 private ở Singapore, không inbound, không NAT.', [], lambda *_: None)


def plan():
    result = generated()
    return plan_cost(load_hcl(result['files']['main.tf']), DEFAULT_USAGE, result['report']['candidate_sha256'])


def product(usage_type, operation, unit):
    return json.dumps({'product': {'attributes': {'usagetype': usage_type, 'operation': operation}},
                       'terms': {'OnDemand': {'term': {'priceDimensions': {'rate': {'unit': unit}}}}}})


def clients(cost_plan):
    products, calculator = Mock(), Mock()
    products.get_products.side_effect = [
        {'PriceList': [product(
            'APS1-Requests-Tier' + ('1' if line['filters'].get('group') == 'S3-API-Tier1' else '2')
            if line['service'] == 'AmazonS3' and line['unit'] == 'Requests' else f'type{i}',
            'operation', line['unit'])]}
        for i, line in enumerate(cost_plan['lines'])
    ]
    calculator.get_usage_lines_estimated_cost.return_value = {
        'rateType': 'BEFORE_DISCOUNTS', 'currency': 'USD', 'totalCost': len(cost_plan['lines']) * .1,
        'lineItems': [{'key': line['key'], 'estimatedCost': {
            'usageAmount': line['amount'], 'usageUnit': line['unit'], 'currency': 'USD', 'cost': .1,
        }} for line in cost_plan['lines']], 'errors': [],
    }
    return products, calculator


class CostPlanTests(unittest.TestCase):
    def test_quantities_and_unknowns_come_from_published_configuration(self):
        value = plan()
        self.assertEqual(5, len(value['lines']))
        self.assertEqual([730, 20, 100, 1000, 10000], [line['amount'] for line in value['lines']])
        self.assertEqual(['Hrs', 'GB-Mo', 'GB-Mo', 'Requests', 'Requests'], [line['unit'] for line in value['lines']])
        self.assertTrue(all(line['filters']['regionCode'] == 'ap-southeast-1' for line in value['lines']))
        self.assertEqual('NOT_ESTIMATED', value['status'])
        self.assertIsNone(value['monthly_subtotal'])
        self.assertIn('assumed gp3', ' '.join(value['assumptions']))

    def test_actual_root_volume_size_overrides_scenario_and_storage_is_monthly(self):
        document = {'provider': {'aws': {'region': 'us-east-1'}}, 'resource': {'aws_instance': {
            'one': {'instance_type': 't3.micro', 'root_block_device': {'volume_type': 'gp3', 'volume_size': 80}},
            'two': {'instance_type': 't3.small'},
        }}}
        value = plan_cost(document, DEFAULT_USAGE | {'monthly_hours': 0}, 'hash')
        self.assertEqual([0, 80, 0, 20], [line['amount'] for line in value['lines']])
        self.assertEqual({'aws_instance.one', 'aws_instance.two'}, {line['address'] for line in value['lines']})

    def test_unsupported_resources_and_symbolic_counts_are_not_priced_as_one(self):
        document = {'provider': {'aws': {'region': 'us-east-1'}}, 'resource': {
            'aws_instance': {'many': {'instance_type': 't3.micro', 'count': 2}}, 'aws_nat_gateway': {'nat': {}},
        }}
        value = plan_cost(document, DEFAULT_USAGE, 'hash')
        self.assertEqual([], value['lines'])
        self.assertIn('multiplicity', ' '.join(value['exclusions']))
        self.assertIn('aws_nat_gateway', ' '.join(value['exclusions']))
        self.assertIsNone(value['monthly_subtotal'])

    def test_invalid_usage_is_rejected(self):
        for change in ({'monthly_hours': -1}, {'monthly_hours': True}, {'root_disk_gb': 0},
                       {'s3_storage_gb': float('nan')}, {'s3_storage_gb': float('inf')},
                       {'s3_put_requests': .5}, {'operating_system': 'unknown'}, {'extra': 1}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate_usage(DEFAULT_USAGE | change)


class CalculatorTests(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec('boto3'), 'Optional requirements-costs.txt not installed')
    def test_sdk_service_model_accepts_the_calculator_wire_contract(self):
        import boto3
        from botocore.stub import Stubber

        value = plan()
        products, response_fixture = clients(value)
        calculator = boto3.client('bcm-pricing-calculator', region_name='us-east-1',
                                  aws_access_key_id='test', aws_secret_access_key='test')
        with Stubber(calculator) as stub:
            stub.add_response('get_usage_lines_estimated_cost', response_fixture.get_usage_lines_estimated_cost.return_value)
            result = AWSCalculator(products, calculator).estimate(value)
            self.assertEqual('0.5', result['monthly_subtotal'])
            stub.assert_no_pending_responses()

    def test_s3_annotation_request_products_are_not_mixed_with_ordinary_requests(self):
        value = plan()
        line = value['lines'][3]
        products, calculator = Mock(), Mock()
        products.get_products.return_value = {'PriceList': [
            product('APS1-Requests-Tier1', '', 'Requests'),
            product('APS1-Requests-Annotation-Tier1', '', 'Requests'),
        ]}
        self.assertEqual(('APS1-Requests-Tier1', ''), AWSCalculator(products, calculator)._dimension(line))
        products.get_products.return_value = {'PriceList': [product('Requests-Tier1', '', 'Requests')]}
        self.assertEqual(('Requests-Tier1', ''), AWSCalculator(products, calculator)._dimension(line))

    def test_exact_aws_request_units_and_decimal_subtotal(self):
        value = plan()
        products, calculator = clients(value)
        result = AWSCalculator(products, calculator).estimate(value)
        self.assertEqual('PARTIAL', result['status'])
        self.assertEqual('0.5', result['monthly_subtotal'])
        self.assertTrue(all(line['status'] == 'PRICED' for line in result['lines']))
        request = calculator.get_usage_lines_estimated_cost.call_args.kwargs
        self.assertEqual('BEFORE_DISCOUNTS', request['rateType'])
        self.assertEqual({'serviceCode': 'AmazonEC2', 'usageType': 'type0', 'operation': 'operation',
                          'key': 'L0', 'amount': 730}, request['usage'][0])
        self.assertEqual(1000, request['usage'][3]['amount'])  # Requests, not thousands of requests.

    def test_partial_aws_errors_never_turn_into_zero_cost_lines(self):
        value = plan()
        products, calculator = clients(value)
        response = calculator.get_usage_lines_estimated_cost.return_value
        response['lineItems'].pop()
        response['errors'] = [{'key': 'L4', 'errorCode': 'NOT_FOUND'}]
        response['totalCost'] = .4
        result = AWSCalculator(products, calculator).estimate(value)
        self.assertEqual('0.4', result['monthly_subtotal'])
        self.assertIsNone(result['lines'][-1]['monthly_cost'])
        self.assertEqual('UNPRICED', result['lines'][-1]['status'])

    def test_invalid_aws_totals_currency_units_and_missing_results_are_rejected(self):
        for failure in ('total', 'currency', 'unit', 'missing', 'duplicate', 'nan'):
            value = plan()
            products, calculator = clients(value)
            response = calculator.get_usage_lines_estimated_cost.return_value
            if failure == 'total': response['totalCost'] = 99
            if failure == 'currency': response['currency'] = 'EUR'
            if failure == 'unit': response['lineItems'][0]['estimatedCost']['usageUnit'] = 'GB-Mo'
            if failure == 'missing': response['lineItems'].pop()
            if failure == 'duplicate': response['lineItems'].append(response['lineItems'][0])
            if failure == 'nan': response['lineItems'][0]['estimatedCost']['cost'] = float('nan')
            with self.subTest(failure=failure), self.assertRaises(PricingError):
                AWSCalculator(products, calculator).estimate(value)

    def test_no_product_match_is_unavailable_not_free(self):
        products, calculator = Mock(), Mock()
        products.get_products.return_value = {'PriceList': []}
        result = AWSCalculator(products, calculator).estimate(plan())
        self.assertEqual('UNAVAILABLE', result['status'])
        self.assertIsNone(result['monthly_subtotal'])
        calculator.get_usage_lines_estimated_cost.assert_not_called()

    def test_disabled_provider_is_explicit_and_has_no_price(self):
        with patch.dict('os.environ', {}, clear=True):
            result = estimate_configured(plan())
        self.assertEqual('NOT_CONFIGURED', result['status'])
        self.assertIsNone(result['monthly_subtotal'])

    @unittest.skipUnless(importlib.util.find_spec('boto3'), 'Optional requirements-costs.txt not installed')
    def test_aws_connection_error_does_not_break_generation_or_leak_details(self):
        with patch.dict('os.environ', {'IAC_COST_PROVIDER': 'aws-calculator'}, clear=True), \
                patch('boto3.Session', side_effect=RuntimeError('secret-credential-value')):
            result = Workflow(cost_estimator=estimate_configured).run('Tạo S3 private ở Singapore.', [], lambda *_: None)
        self.assertEqual('SUCCEEDED', result['status'])
        estimate = json.loads(result['files']['monthly-cost.json'])
        self.assertEqual('UNAVAILABLE', estimate['status'])
        self.assertIsNone(estimate['monthly_subtotal'])
        self.assertNotIn('secret-credential-value', json.dumps(estimate))


class CostServiceTests(unittest.TestCase):
    def test_estimates_persist_replay_and_leave_infrastructure_unchanged(self):
        result = generated()
        run = {'status': 'SUCCEEDED', **result}
        original_files = dict(run['files'])
        store = Mock()
        store.get.return_value = run
        estimator = Mock(side_effect=lambda value: value | {'status': 'PARTIAL', 'monthly_subtotal': '12.34'})
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'costs.sqlite'
            service = MonthlyCostService(store, CostRepository(path), estimator)
            first = service.calculate('run', {'usage': DEFAULT_USAGE}, 'key')
            self.assertEqual(first, service.calculate('run', {'usage': DEFAULT_USAGE}, 'key'))
            self.assertEqual(first, MonthlyCostService(store, CostRepository(path)).get('run'))
            estimator.assert_called_once()
            with self.assertRaises(RequestError) as error:
                service.calculate('run', {'usage': DEFAULT_USAGE | {'monthly_hours': 200}}, 'key')
            self.assertEqual(409, error.exception.status)
        self.assertEqual(original_files, run['files'])

    def test_workflow_export_cost_is_bound_to_terraform_hash_and_manifest(self):
        result = generated()
        estimate = json.loads(result['files']['monthly-cost.json'])
        manifest = json.loads(result['files']['manifest.json'])
        self.assertEqual(result['report']['candidate_sha256'], estimate['source_sha256'])
        self.assertIn('monthly-cost.json', manifest['artifacts'])


if __name__ == '__main__':
    unittest.main()
