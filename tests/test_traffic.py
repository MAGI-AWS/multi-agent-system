from copy import deepcopy
import unittest
import xml.etree.ElementTree as ET

from iac_agent.diagram import diagram
from iac_agent.hcl import load_hcl
from iac_agent.traffic import public_ingress
from iac_agent.websites.terraform import render


class TrafficTests(unittest.TestCase):
    def setUp(self):
        self.document = load_hcl(render({'application': 'Nginx website', 'region': 'ap-southeast-1',
            'instance_type': 't3.small', 'delivery': 'container', 'image': 'nginx:stable', 'port': 80}))

    def test_public_website_exports_default_visible_request_response_path_with_evidence(self):
        graph, xml = diagram(self.document, 'candidate')
        traffic = [edge for edge in graph['edges'] if edge['kind'] == 'traffic']
        self.assertEqual([('internet', 'aws_internet_gateway.app'),
                          ('aws_internet_gateway.app', 'aws_instance.app')],
                         [(edge['from'], edge['to']) for edge in traffic])
        self.assertTrue(all(edge['direction'] == 'request_response' and edge['evidence'] for edge in traffic))
        cells = {cell.get('id'): cell for cell in ET.fromstring(xml).iter('mxCell')}
        self.assertEqual('1', cells['internet'].get('parent'))
        self.assertIn('HTTP 80', cells['traffic:0:0'].get('value'))
        for key in ('traffic:0:0', 'traffic:0:1'):
            self.assertNotIn('magiDetail=1', cells[key].get('style'))
            self.assertIn('startArrow=classic', cells[key].get('style'))
        self.assertIn('runtime', graph['traffic_assumptions'][0])

    def test_missing_or_mismatched_network_permission_never_draws_a_public_path(self):
        mutations = [
            ('aws_instance', 'app', 'associate_public_ip_address', False),
            ('aws_instance', 'app', 'vpc_security_group_ids', []),
            ('aws_subnet', 'public', 'vpc_id', '${aws_vpc.missing.id}'),
            ('aws_security_group', 'app', 'ingress', []),
            ('aws_security_group', 'app', 'vpc_id', '${aws_vpc.other.id}'),
            ('aws_internet_gateway', 'app', 'vpc_id', '${aws_vpc.other.id}'),
            ('aws_route_table', 'public', 'vpc_id', '${aws_vpc.other.id}'),
            ('aws_route_table_association', 'public', 'route_table_id', '${aws_route_table.other.id}'),
            ('aws_route', 'internet', 'destination_cidr_block', '10.0.0.0/8'),
            ('aws_route', 'internet', 'gateway_id', '${aws_nat_gateway.app.id}'),
        ]
        for kind, name, key, value in mutations:
            with self.subTest(kind=kind, key=key):
                doc = deepcopy(self.document)
                doc['resource'][kind][name][key] = value
                self.assertEqual([], public_ingress(doc['resource']))
                graph, xml = diagram(doc, 'candidate')
                self.assertFalse(any(edge['kind'] == 'traffic' for edge in graph['edges']))
                self.assertNotIn('Internet / clients', xml)

    def test_private_ingress_and_ipv6_only_rules_are_not_public_ipv4_paths(self):
        for rule in ({'cidr_blocks': ['10.0.0.0/8']}, {'cidr_blocks': [], 'ipv6_cidr_blocks': ['::/0']}):
            doc = deepcopy(self.document)
            doc['resource']['aws_security_group']['app']['ingress'][0].update(rule)
            self.assertEqual([], public_ingress(doc['resource']))

    def test_no_s3_data_flow_is_invented(self):
        self.document['resource']['aws_s3_bucket'] = {'app': {}}
        graph, _ = diagram(self.document, 'candidate')
        self.assertFalse(any(edge['kind'] == 'traffic' and 'aws_s3_bucket.app' in (edge['from'], edge['to'])
                             for edge in graph['edges']))
