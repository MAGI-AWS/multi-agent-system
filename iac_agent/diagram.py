"""Export an editable AWS architecture diagram from verified Terraform."""

import json
import xml.etree.ElementTree as ET

from .terraform import ref
from .traffic import public_ingress


ARCHITECTURE_STANDARD = "magi-aws.drawio.v1"
AWS4 = "mxgraph.aws4."
ICON_SIZE = 48
GROUP_STYLES = {
    "cloud": ("group_aws_cloud_alt", "#232F3E", False),
    "vpc": ("group_vpc2", "#8C4FFF", False),
    "subnet": ("group_security_group", "#687991", True),
}


def diagram(doc: dict, candidate_hash: str) -> tuple[dict, str]:
    resources = doc["resource"]
    region = doc["provider"]["aws"]["region"]
    subnets = resources.get("aws_subnet", {})
    instances = resources.get("aws_instance", {})
    has_bucket = "aws_s3_bucket" in resources
    has_vpc = "aws_vpc" in resources
    traffic = public_ingress(resources)
    has_gateway = bool(resources.get('aws_internet_gateway'))
    subnet_width, subnet_height = 198, 116
    subnet_top, subnet_gap = 46, 20
    vpc_width = 488 if has_gateway else 374
    subnet_x = 138 if has_gateway else 24
    vpc_height = subnet_top + len(subnets) * subnet_height + max(0, len(subnets) - 1) * subnet_gap + 34
    if resources.get('aws_internet_gateway'):
        vpc_height = max(vpc_height, 270)
    if has_vpc and not traffic:
        vpc_height += 24
    region_width = vpc_width + (140 if has_bucket else 0) + 36 if has_vpc else 208
    region_height = vpc_height + 38 if has_vpc else 126

    root = ET.Element("mxfile", {"compressed": "false", "vars": json.dumps({
        "architecture_standard": ARCHITECTURE_STANDARD, "terraform_sha256": candidate_hash,
    }, separators=(",", ":"))})
    page = ET.SubElement(root, "diagram", {"id": "architecture", "name": "AWS Architecture"})
    model = ET.SubElement(page, "mxGraphModel", {"grid": "1", "gridSize": "10", "page": "1"})
    cells = ET.SubElement(model, "root")
    ET.SubElement(cells, "mxCell", {"id": "0"})
    ET.SubElement(cells, "mxCell", {"id": "1", "parent": "0"})
    graph = {
        "standard": ARCHITECTURE_STANDARD, "candidate_sha256": candidate_hash,
        "region": region, "nodes": [], "edges": [],
    }

    def vertex(address, label, parent, box, style):
        cell = ET.SubElement(cells, "mxCell", {
            "id": address, "value": label, "parent": parent, "vertex": "1", "style": style,
        })
        x, y, width, height = box
        ET.SubElement(cell, "mxGeometry", {"as": "geometry", "x": str(x), "y": str(y),
                                           "width": str(width), "height": str(height)})

    def group(address, label, parent, box, kind):
        icon, color, dashed = GROUP_STYLES[kind]
        vertex(address, label, parent, box,
               f"shape={AWS4}group;grIcon={AWS4}{icon};strokeColor={color};fillColor=none;"
               f"dashed={int(dashed)};rounded=0;container=1;collapsible=0;pointerEvents={int(kind != 'cloud')};"
               "align=left;verticalAlign=top;spacingLeft=30;fontSize=12;fontColor=#232F3E;html=0;")

    def resource(address, label, parent, x, y, icon, color, *, service_icon=False):
        if service_icon:
            shape = f"shape={AWS4}resourceIcon;resIcon={AWS4}{icon};strokeColor=#ffffff;"
        else:
            shape = f"shape={AWS4}{icon};strokeColor=none;"
        vertex(address, label, parent, (x, y, ICON_SIZE, ICON_SIZE), shape +
               f"fillColor={color};verticalLabelPosition=bottom;verticalAlign=top;align=center;"
               "fontColor=#232F3E;fontSize=12;html=0;aspect=fixed;" +
               ("magiDetail=1;" if address.startswith(("aws_route_table.", "aws_security_group.")) else ""))

    def node(address, kind, parent):
        graph["nodes"].append({"id": address, "type": kind, "parent": parent})
        if parent != "region":
            graph["edges"].append({"kind": "contains", "from": parent, "to": address})

    def relation(source, target, kind, field, source_ref, points, anchors):
        edge = ET.SubElement(cells, "mxCell", {
            "id": f"{kind}:{source}:{target}", "edge": "1", "source": source, "target": target,
            "parent": "aws_vpc.app",
            "style": "magiDetail=1;edgeStyle=orthogonalEdgeStyle;rounded=0;dashed=1;endArrow=classic;"
                     "html=0;strokeColor=#3D4E63;dashPattern=3 3;" + anchors,
        })
        geometry = ET.SubElement(edge, "mxGeometry", {"relative": "1", "as": "geometry"})
        bends = ET.SubElement(geometry, "Array", {"as": "points"})
        for x, y in points:
            ET.SubElement(bends, "mxPoint", {"x": str(x), "y": str(y)})
        graph["edges"].append({
            "kind": kind, "from": source, "to": target,
            "evidence": {"terraform_address": source_ref, "field": field},
        })

    cloud_x = 200 if traffic else 20
    group("cloud", f"AWS Cloud · {region}", "1", (cloud_x, 20, region_width + 40, region_height + 52), "cloud")
    # A single-region export keeps the region scope without drawing a second outer border.
    vertex("region", "", "cloud", (20, 32, region_width, region_height),
           "shape=rectangle;fillColor=none;strokeColor=none;container=1;collapsible=0;pointerEvents=0;")
    if has_vpc:
        vpc = "aws_vpc.app"
        group(vpc, "VPC", "region", (16, 16, vpc_width, vpc_height), "vpc")
        node(vpc, "vpc", "region")
        subnet_y: dict[str, int] = {}
        for index, name in enumerate(subnets):
            address = f"aws_subnet.{name}"
            subnet_y[address] = y = subnet_top + index * (subnet_height + subnet_gap)
            label = 'Public subnet' if subnets[name].get('map_public_ip_on_launch') else 'Isolated subnet'
            group(address, label, vpc, (subnet_x, y, subnet_width, subnet_height), "subnet")
            node(address, "subnet", vpc)

        control_x = vpc_width - 86
        route_lane = control_x - 24
        security_lane = control_x - 42
        route_name = 'public' if 'public' in resources.get('aws_route_table', {}) else 'isolated'
        route = f'aws_route_table.{route_name}'
        if route_name in resources.get("aws_route_table", {}):
            # The AWS route_table stencil includes example CIDRs as part of its icon geometry.
            resource(route, "Route table", vpc, control_x, 51, "router", "#8C4FFF")
            node(route, "route_table", vpc)
            for name, properties in resources.get("aws_route_table_association", {}).items():
                subnet = next((address for address in subnet_y if properties.get("subnet_id") == ref(f"{address}.id")), None)
                if subnet and properties.get("route_table_id") == ref(f"{route}.id"):
                    relation(subnet, route, "route_association", "subnet_id, route_table_id",
                             f"aws_route_table_association.{name}", [(route_lane, subnet_y[subnet] + 29), (route_lane, 75)],
                             "exitX=1;exitY=0.25;entryX=0;entryY=0.5;")

        security = "aws_security_group.app"
        if "app" in resources.get("aws_security_group", {}):
            resource(security, "Security group", vpc, control_x, 118, "group_security_group", "#C94633")
            node(security, "security_group", vpc)
        gateway = 'aws_internet_gateway.app'
        if 'app' in resources.get('aws_internet_gateway', {}):
            resource(gateway, 'Internet Gateway', vpc, 24, subnet_top + 40, 'internet_gateway', '#8C4FFF')
            node(gateway, 'internet_gateway', vpc)
            for name, properties in resources.get('aws_route', {}).items():
                if properties.get('route_table_id') == ref(f'{route}.id') and properties.get('gateway_id') == ref(f'{gateway}.id'):
                    relation(route, gateway, 'gateway_reference', 'route_table_id, gateway_id', f'aws_route.{name}',
                             [(control_x + 24, 30), (48, 30)], 'exitX=0.5;exitY=0;entryX=0.5;entryY=0;')
        for name, instance in instances.items():
            address = f"aws_instance.{name}"
            subnet = next((item for item in subnet_y if instance["subnet_id"] == ref(f"{item}.id")), None)
            if subnet is None:
                raise ValueError("EC2 has no verified subnet")
            resource(address, "EC2", subnet, 75, 40, "ec2", "#ED7100", service_icon=True)
            node(address, "ec2", subnet)
            if ("app" in resources.get("aws_security_group", {})
                    and ref(f"{security}.id") in instance.get("vpc_security_group_ids", [])):
                relation(address, security, "security_group_attachment", "vpc_security_group_ids", address,
                         [(security_lane, subnet_y[subnet] + 64), (security_lane, 142)],
                         "exitX=1;exitY=0.5;entryX=0;entryY=0.5;")

        if not traffic:
            vertex('network-note', 'No verified inbound Internet path', vpc,
                   (20, vpc_height - 26, vpc_width - 40, 20),
                   'text;html=0;align=left;fontSize=11;fontColor=#687991;strokeColor=none;fillColor=none;')

    if traffic:
        vertex('internet', 'Internet / clients', '1',
               (30, 20 + 32 + 16 + subnet_top + 40, 96, 48),
               'shape=cloud;fillColor=#E8F4FA;strokeColor=#147EBA;fontColor=#126A9C;'
               'verticalLabelPosition=bottom;verticalAlign=top;align=center;fontSize=12;html=0;')
        graph['nodes'].append({'id': 'internet', 'type': 'internet', 'parent': '1'})
        graph['traffic_assumptions'] = [
            'Configuration inference only; no runtime probe or application health check.',
            'Default network ACL; custom ACLs, host firewall and application listeners are not evaluated.',
            'Return arrows represent stateful replies to accepted connections, not unrestricted outbound access.',
        ]
        for index, path in enumerate(traffic):
            for segment, (source, target, label) in enumerate([
                ('internet', path['gateway'], f'1 · {path["label"]}'),
                (path['gateway'], path['instance'], '2 · SG allows ingress'),
            ]):
                edge = ET.SubElement(cells, 'mxCell', {
                    'id': f'traffic:{index}:{segment}', 'value': label, 'edge': '1', 'parent': '1',
                    'source': source, 'target': target,
                    'style': 'edgeStyle=orthogonalEdgeStyle;rounded=1;strokeWidth=2;'
                             'strokeColor=#147EBA;fontColor=#126A9C;fontSize=11;labelBackgroundColor=#ffffff;'
                             'startArrow=classic;startFill=1;endArrow=classic;endFill=1;html=0;'
                             'exitX=1;exitY=0.5;entryX=0;entryY=0.5;',
                })
                ET.SubElement(edge, 'mxGeometry', {'relative': '1', 'as': 'geometry'})
                graph['edges'].append({'kind': 'traffic', 'from': source, 'to': target,
                    'direction': 'request_response', 'label': label, 'evidence': path['evidence']})
        vertex('traffic-legend', 'Blue arrows: request / response · configured route + SG, not a live probe',
               '1', (30, region_height + 88, region_width + 210, 24),
               'text;html=0;align=left;fontSize=11;fontColor=#126A9C;strokeColor=none;fillColor=none;')

    if has_bucket:
        x = region_width - 94 if has_vpc else (region_width - ICON_SIZE) // 2
        resource("aws_s3_bucket.app", "Private S3", "region", x, 76 if has_vpc else 34, "s3", "#7AA116", service_icon=True)
        node("aws_s3_bucket.app", "s3", "region")

    # Decode the large containers first and keep all foreground resources after
    # connectors. Their parent links retain real Draw.io nesting for editing.
    def paint_order(cell):
        if cell.get("vertex") != "1":
            return (1 if cell.get("edge") == "1" else -1, 0)
        if "container=1;" in cell.get("style", ""):
            geometry = cell.find("mxGeometry")
            return (0, -float(geometry.get("width")) * float(geometry.get("height")))
        return (2, 0)

    cells[:] = sorted(cells, key=paint_order)
    identifiers = {cell.attrib["id"] for cell in cells}
    if len(identifiers) != len(cells) or any(
        cell.get(attribute) not in identifiers
        for cell in cells for attribute in ("parent", "source", "target") if attribute in cell.attrib
    ):
        raise ValueError("Invalid draw.io cell references")
    ET.indent(root)
    return graph, ET.tostring(root, encoding="unicode", xml_declaration=True) + "\n"
