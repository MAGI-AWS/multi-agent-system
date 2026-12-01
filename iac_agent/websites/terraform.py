"""Render a public HTTP EC2 server with SSM administration; no AWS calls are made."""

import json

from lark.exceptions import LarkError

from ..hcl import load_hcl, render_hcl
from ..terraform import TERRAFORM_SETTINGS, ref


def bootstrap(spec):
    if spec['delivery'] == 'container':
        return ('#!/bin/bash\nset -euo pipefail\n'
                'dnf install -y docker\nsystemctl enable --now docker\n'
                f"docker run -d --restart unless-stopped --name website -p 80:{spec['port']} {spec['image']}\n")
    return '#!/bin/bash\nset -euo pipefail\ndnf install -y nginx\nsystemctl enable --now nginx\n'


def render(spec):
    assume = {'Version': '2012-10-17', 'Statement': [{'Effect': 'Allow',
              'Principal': {'Service': 'ec2.amazonaws.com'}, 'Action': 'sts:AssumeRole'}]}
    ingress = {'description': 'Public HTTP', 'from_port': 80, 'to_port': 80, 'protocol': 'tcp',
               'cidr_blocks': ['0.0.0.0/0'], 'ipv6_cidr_blocks': [], 'prefix_list_ids': [],
               'security_groups': [], 'self': False}
    egress = {**ingress, 'description': 'Package downloads and SSM', 'from_port': 0, 'to_port': 0, 'protocol': '-1'}
    resources = {
        'aws_vpc': {'app': {'cidr_block': '10.42.0.0/16', 'enable_dns_support': True, 'enable_dns_hostnames': True}},
        'aws_subnet': {'public': {'vpc_id': ref('aws_vpc.app.id'), 'cidr_block': '10.42.1.0/24',
                                 'map_public_ip_on_launch': True, 'assign_ipv6_address_on_creation': False}},
        'aws_internet_gateway': {'app': {'vpc_id': ref('aws_vpc.app.id')}},
        'aws_route_table': {'public': {'vpc_id': ref('aws_vpc.app.id')}},
        'aws_route': {'internet': {'route_table_id': ref('aws_route_table.public.id'),
                                   'destination_cidr_block': '0.0.0.0/0', 'gateway_id': ref('aws_internet_gateway.app.id')}},
        'aws_route_table_association': {'public': {'subnet_id': ref('aws_subnet.public.id'),
                                                'route_table_id': ref('aws_route_table.public.id')}},
        'aws_security_group': {'app': {'vpc_id': ref('aws_vpc.app.id'), 'description': 'Website HTTP; administration through SSM',
                                      'ingress': [ingress], 'egress': [egress]}},
        'aws_iam_role': {'server': {'name_prefix': 'magi-web-', 'assume_role_policy': json.dumps(assume)}},
        'aws_iam_role_policy_attachment': {'ssm': {'role': ref('aws_iam_role.server.name'),
                                                 'policy_arn': 'arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore'}},
        'aws_iam_instance_profile': {'server': {'name_prefix': 'magi-web-', 'role': ref('aws_iam_role.server.name')}},
        'aws_instance': {'app': {'ami': ref('data.aws_ssm_parameter.al2023.value'), 'instance_type': spec['instance_type'],
                                 'subnet_id': ref('aws_subnet.public.id'), 'vpc_security_group_ids': [ref('aws_security_group.app.id')],
                                 'associate_public_ip_address': True, 'iam_instance_profile': ref('aws_iam_instance_profile.server.name'),
                                 'metadata_options': {'http_tokens': 'required', 'http_put_response_hop_limit': 1},
                                 'root_block_device': {'encrypted': True, 'volume_type': 'gp3', 'volume_size': 20},
                                 'user_data': bootstrap(spec), 'user_data_replace_on_change': True,
                                 'depends_on': [ref('aws_route.internet'), ref('aws_route_table_association.public'),
                                                ref('aws_iam_role_policy_attachment.ssm')]}}
    }
    return render_hcl({'terraform': TERRAFORM_SETTINGS, 'provider': {'aws': {'region': spec['region']}},
        'data': {'aws_ssm_parameter': {'al2023': {'name': '/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-6.1-x86_64'}}},
        'resource': resources, 'output': {'public_ip': {'value': ref('aws_instance.app.public_ip')},
                                         'instance_id': {'value': ref('aws_instance.app.id')}}})


def verify(source, spec):
    """Read the emitted HCL back; template construction is not validation evidence."""
    try:
        document = load_hcl(source)
    except (LarkError, ValueError, KeyError, TypeError):
        return None, [{'id': 'terraform.hcl', 'required': True, 'status': 'FAIL'}]
    resources = document['resource']
    network = resources.get('aws_vpc', {}).get('app', {})
    subnet = resources.get('aws_subnet', {}).get('public', {})
    route = resources.get('aws_route', {}).get('internet', {})
    association = resources.get('aws_route_table_association', {}).get('public', {})
    group = resources.get('aws_security_group', {}).get('app', {})
    instance = resources.get('aws_instance', {}).get('app', {})
    ingress, egress = group.get('ingress', []), group.get('egress', [])
    role = resources.get('aws_iam_role', {}).get('server', {})
    try:
        trust = json.loads(role.get('assume_role_policy', '{}'))
    except ValueError:
        trust = {}
    expected_kinds = {'aws_vpc', 'aws_subnet', 'aws_internet_gateway', 'aws_route_table', 'aws_route',
                      'aws_route_table_association', 'aws_security_group', 'aws_instance', 'aws_iam_role',
                      'aws_iam_instance_profile', 'aws_iam_role_policy_attachment'}
    checks = [{'id': 'terraform.hcl', 'required': True, 'status': 'PASS'}]
    observations = {
        'web.region': document.get('provider') == {'aws': {'region': spec['region']}},
        'web.network': (network.get('cidr_block') == '10.42.0.0/16'
            and subnet.get('vpc_id') == ref('aws_vpc.app.id') and subnet.get('cidr_block') == '10.42.1.0/24'
            and subnet.get('map_public_ip_on_launch') is True
            and resources.get('aws_internet_gateway', {}).get('app', {}).get('vpc_id') == ref('aws_vpc.app.id')
            and resources.get('aws_route_table', {}).get('public', {}).get('vpc_id') == ref('aws_vpc.app.id')
            and route == {'route_table_id': ref('aws_route_table.public.id'), 'destination_cidr_block': '0.0.0.0/0', 'gateway_id': ref('aws_internet_gateway.app.id')}
            and association == {'subnet_id': ref('aws_subnet.public.id'), 'route_table_id': ref('aws_route_table.public.id')}),
        'web.http_only': (group.get('vpc_id') == ref('aws_vpc.app.id') and len(ingress) == 1 and len(egress) == 1
            and ingress[0].get('from_port') == 80 and ingress[0].get('to_port') == 80
            and ingress[0].get('protocol') == 'tcp' and ingress[0].get('cidr_blocks') == ['0.0.0.0/0']
            and not ingress[0].get('ipv6_cidr_blocks') and not ingress[0].get('self')
            and egress[0].get('protocol') == '-1' and egress[0].get('cidr_blocks') == ['0.0.0.0/0']),
        'web.instance': (instance.get('instance_type') == spec['instance_type']
            and instance.get('ami') == ref('data.aws_ssm_parameter.al2023.value')
            and instance.get('subnet_id') == ref('aws_subnet.public.id')
            and instance.get('vpc_security_group_ids') == [ref('aws_security_group.app.id')]
            and instance.get('associate_public_ip_address') is True
            and instance.get('metadata_options', {}).get('http_tokens') == 'required'
            and instance.get('root_block_device') == {'encrypted': True, 'volume_type': 'gp3', 'volume_size': 20}
            and instance.get('user_data') == bootstrap(spec)),
        'web.ssm_access': (trust == {'Version': '2012-10-17', 'Statement': [{'Effect': 'Allow', 'Principal': {'Service': 'ec2.amazonaws.com'}, 'Action': 'sts:AssumeRole'}]}
            and resources.get('aws_iam_role_policy_attachment', {}).get('ssm') == {'role': ref('aws_iam_role.server.name'), 'policy_arn': 'arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore'}
            and resources.get('aws_iam_instance_profile', {}).get('server', {}).get('role') == ref('aws_iam_role.server.name')
            and instance.get('iam_instance_profile') == ref('aws_iam_instance_profile.server.name')),
        'web.structure': (set(resources) == expected_kinds and all(len(group) == 1 for group in resources.values())
            and document.get('terraform') == TERRAFORM_SETTINGS and set(document) <= {'terraform', 'provider', 'resource', 'data', 'output'}),
        'web.ami_source': document.get('data') == {'aws_ssm_parameter': {'al2023': {'name': '/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-6.1-x86_64'}}},
    }
    checks.extend({'id': key, 'required': True, 'status': 'PASS' if passed else 'FAIL', 'evidence': {'file': 'main.tf'}}
                  for key, passed in observations.items())
    return document, checks


def guide(spec):
    mode = ('The bootstrap installs Docker and attempts to start your provided public image. Image availability and app health are not verified.'
            if spec['delivery'] == 'container' else
            'The bootstrap installs Nginx with its default check page. YOUR WEBSITE CODE IS NOT INSTALLED. Use Session Manager to upload/install your application.')
    return f'''# Website server handoff

Application: {spec['application']}
Region: {spec['region']}; instance: {spec['instance_type']}; root disk: encrypted 20 GiB gp3.

This package is generated infrastructure, not a deployed or tested website.
{mode}

Review the Terraform, IAM role and bootstrap before running init/plan/apply in your AWS account.
You need AWS permissions for the declared EC2/VPC/IAM resources, iam:PassRole and ssm:GetParameter.
The AMI is resolved from AWS's public Amazon Linux 2023 kernel-6.1 x86_64 parameter in the chosen region.
Apply requires AWS credentials; MAGI-AWS has not applied it.

After your own successful apply, obtain public_ip and instance_id from Terraform outputs.
Open http://PUBLIC_IP and inspect cloud-init logs if bootstrap fails. The public IP may change.
For administration, open EC2 > Connect > Session Manager with an authorized IAM identity.
SSM connectivity and package/image downloads require working outbound Internet access.
No inbound SSH port or SSH private key is configured.

This starting configuration exposes HTTP 80. TLS, domain setup, HA, backups, database,
secret injection, persistent container data and deployment pipelines require additional design.
Do not use this HTTP-only starting configuration to transmit credentials or payment data.
Monthly cost excludes additional items listed in monthly-cost.json, including public IPv4.

Deferred user requirements: {json.dumps(spec.get('deferred_requirements', []), ensure_ascii=False)}
'''
