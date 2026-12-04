"""Infer configured public IPv4 ingress; this is not a runtime probe."""

from .terraform import ref


def public_ingress(resources: dict) -> list[dict]:
    paths = []
    for name, instance in resources.get('aws_instance', {}).items():
        if instance.get('associate_public_ip_address') is not True:
            continue
        subnet = next(((key, value) for key, value in resources.get('aws_subnet', {}).items()
                       if instance.get('subnet_id') == ref(f'aws_subnet.{key}.id')), None)
        if not subnet:
            continue
        subnet_name, subnet_properties = subnet
        vpc = subnet_properties.get('vpc_id')
        if not any(vpc == ref(f'aws_vpc.{key}.id') for key in resources.get('aws_vpc', {})):
            continue
        for association_name, association in resources.get('aws_route_table_association', {}).items():
            if association.get('subnet_id') != ref(f'aws_subnet.{subnet_name}.id'):
                continue
            table = next((key for key, value in resources.get('aws_route_table', {}).items()
                          if association.get('route_table_id') == ref(f'aws_route_table.{key}.id')
                          and value.get('vpc_id') == vpc), None)
            if not table:
                continue
            for route_name, route in resources.get('aws_route', {}).items():
                if (route.get('route_table_id') != ref(f'aws_route_table.{table}.id')
                        or route.get('destination_cidr_block') != '0.0.0.0/0'):
                    continue
                gateway = next((key for key, value in resources.get('aws_internet_gateway', {}).items()
                                if route.get('gateway_id') == ref(f'aws_internet_gateway.{key}.id')
                                and value.get('vpc_id') == vpc), None)
                if not gateway:
                    continue
                for group_name, group in resources.get('aws_security_group', {}).items():
                    if (ref(f'aws_security_group.{group_name}.id') not in instance.get('vpc_security_group_ids', [])
                            or group.get('vpc_id') != vpc):
                        continue
                    for index, rule in enumerate(group.get('ingress', [])):
                        low, high = rule.get('from_port'), rule.get('to_port')
                        if ('0.0.0.0/0' not in rule.get('cidr_blocks', [])
                                or rule.get('protocol') not in ('tcp', '6')
                                or type(low) is not int or type(high) is not int
                                or not 1 <= low <= high <= 65535):
                            continue
                        ports = str(low) if low == high else f'{low}–{high}'
                        protocol = {80: 'HTTP', 443: 'HTTPS'}.get(low, 'TCP') if low == high else 'TCP'
                        paths.append({
                            'gateway': f'aws_internet_gateway.{gateway}',
                            'instance': f'aws_instance.{name}', 'label': f'{protocol} {ports}',
                            'evidence': [
                                {'terraform_address': f'aws_instance.{name}', 'field': 'subnet_id, associate_public_ip_address, vpc_security_group_ids'},
                                {'terraform_address': f'aws_subnet.{subnet_name}', 'field': 'vpc_id'},
                                {'terraform_address': f'aws_route_table.{table}', 'field': 'vpc_id'},
                                {'terraform_address': f'aws_route_table_association.{association_name}', 'field': 'subnet_id, route_table_id'},
                                {'terraform_address': f'aws_route.{route_name}', 'field': 'destination_cidr_block, gateway_id, route_table_id'},
                                {'terraform_address': f'aws_internet_gateway.{gateway}', 'field': 'vpc_id'},
                                {'terraform_address': f'aws_security_group.{group_name}', 'field': f'ingress[{index}]'},
                            ],
                        })
    return paths
