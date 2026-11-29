"""Inspect a rendered Terraform file and evaluate its catalog criteria."""

from lark.exceptions import LarkError

from .catalog import BUCKET_PREFIX, BUCKET_VARIABLE
from .hcl import load_hcl
from .terraform import FILE_NAME, PUBLIC_ACCESS_FLAGS, TERRAFORM_SETTINGS, ref


NETWORK_RESOURCES = {"aws_vpc", "aws_subnet", "aws_route_table", "aws_route_table_association"}
EC2_RESOURCES = {"aws_instance", "aws_security_group"}
S3_RESOURCES = {"aws_s3_bucket", "aws_s3_bucket_public_access_block", "aws_s3_bucket_server_side_encryption_configuration"}
S3_VERSIONING = "aws_s3_bucket_versioning"
SUPPORTED_RESOURCES = NETWORK_RESOURCES | EC2_RESOURCES | S3_RESOURCES | {S3_VERSIONING}
ALLOWED_BLOCKS = {"terraform", "provider", "resource", "variable"}


def inspect_hcl(candidate: str) -> tuple[dict | None, list[dict]]:
    """Return a parsed document only after the syntax and catalog preflight pass."""
    syntax = {"id": "terraform.hcl", "required": True, "status": "PASS", "evidence": {"file": FILE_NAME}}
    try:
        document = load_hcl(candidate)
        structure = preflight(document)
    except (LarkError, KeyError, AttributeError, TypeError, ValueError):
        return None, [dict(syntax, status="FAIL")]
    approved = document if structure["status"] == "PASS" else None
    return approved, [syntax, structure]


def preflight(document: dict) -> dict:
    unexpected_resources = sorted(document.get("resource", {}).keys() - SUPPORTED_RESOURCES)
    unexpected_blocks = sorted(document.keys() - ALLOWED_BLOCKS)
    approved = (
        not unexpected_resources
        and not unexpected_blocks
        and set(document.get("provider", {})) == {"aws"}
        and document.get("terraform") == TERRAFORM_SETTINGS
    )
    return {
        "id": "catalog.preflight",
        "required": True,
        "status": "PASS" if approved else "FAIL",
        "evidence": {"unexpected_resource_types": unexpected_resources, "unexpected_blocks": unexpected_blocks},
    }


def _app_resource(resources: dict, kind: str) -> dict:
    return resources.get(kind, {}).get("app", {})


def _workloads(resources: dict, criteria: list[dict]) -> list[bool] | None:
    network, ec2, s3 = next(criterion["expected"] for criterion in criteria if criterion["id"] == "catalog.workloads")
    expected_types = set()
    if network:
        expected_types.update(NETWORK_RESOURCES)
    if ec2:
        expected_types.update(EC2_RESOURCES)
    if s3:
        expected_types.update(S3_RESOURCES)
        if any(criterion["id"] == "s3.versioning" and criterion["expected"] for criterion in criteria):
            expected_types.add(S3_VERSIONING)
    if resources.keys() != expected_types:
        return None
    return [set(resources.get(kind, {})) == {"app"} for kind in ("aws_vpc", "aws_instance", "aws_s3_bucket")]


def _isolated_subnet_cidrs(resources: dict) -> list[str] | None:
    subnets = resources.get("aws_subnet", {})
    associations = resources.get("aws_route_table_association", {})
    expected_vpc = ref("aws_vpc.app.id")
    if not subnets or resources.get("aws_route_table", {}) != {"isolated": {"vpc_id": expected_vpc}}:
        return None
    if associations.keys() != subnets.keys():
        return None
    for name, fields in subnets.items():
        expected_association = {
            "subnet_id": ref(f"aws_subnet.{name}.id"),
            "route_table_id": ref("aws_route_table.isolated.id"),
        }
        if (fields.get("vpc_id") != expected_vpc
                or fields.get("map_public_ip_on_launch") is not False
                or fields.get("assign_ipv6_address_on_creation") is not False
                or associations[name] != expected_association):
            return None
    return [fields.get("cidr_block") for fields in subnets.values()]


def _ec2_observations(resources: dict, variables: dict) -> dict:
    instance = _app_resource(resources, "aws_instance")
    security_group = _app_resource(resources, "aws_security_group")
    subnets = resources.get("aws_subnet", {})
    selected_subnet = next(
        (fields for name, fields in subnets.items() if instance.get("subnet_id") == ref(f"aws_subnet.{name}.id")),
        {},
    )
    isolated = bool(
        security_group
        and instance.get("associate_public_ip_address") is False
        and instance.get("vpc_security_group_ids") == [ref("aws_security_group.app.id")]
        and instance.get("metadata_options", {}).get("http_tokens") == "required"
        and instance.get("root_block_device", {}).get("encrypted") is True
        and security_group.get("vpc_id") == ref("aws_vpc.app.id")
        and security_group.get("ingress") == []
        and security_group.get("egress") == []
    )
    ami = instance.get("ami")
    if ami == ref("var.ami_id") and "ami_id" in variables:
        ami = "variable"
    return {
        "ec2.subnet_cidr": (selected_subnet.get("cidr_block"), "aws_instance.app.subnet_id"),
        "ec2.instance_type": (instance.get("instance_type"), "aws_instance.app.instance_type"),
        "ec2.ami": (ami, "aws_instance.app.ami"),
        "ec2.isolated": (isolated, "aws_instance.app"),
    }


def _s3_observations(resources: dict, variables: dict) -> dict:
    bucket = _app_resource(resources, "aws_s3_bucket")
    access = _app_resource(resources, "aws_s3_bucket_public_access_block")
    encryption = _app_resource(resources, "aws_s3_bucket_server_side_encryption_configuration")
    versioning = _app_resource(resources, S3_VERSIONING)
    expected_bucket = ref("aws_s3_bucket.app.id")
    private = (
        set(resources.get("aws_s3_bucket", {})) == {"app"}
        and access.get("bucket") == expected_bucket
        and all(access.get(flag) is True for flag in PUBLIC_ACCESS_FLAGS)
        and encryption.get("bucket") == expected_bucket
        and encryption.get("rule", {}).get("apply_server_side_encryption_by_default", {}).get("sse_algorithm") == "AES256"
    )

    bucket_name = bucket.get("bucket")
    if bucket == {"bucket_prefix": "iac-agent-"}:
        bucket_name = BUCKET_PREFIX
    elif bucket_name == ref("var.bucket_name") and "bucket_name" in variables:
        bucket_name = BUCKET_VARIABLE

    versioning_enabled = False
    if versioning:
        enabled = (versioning.get("bucket") == expected_bucket
                   and versioning.get("versioning_configuration", {}).get("status") == "Enabled")
        versioning_enabled = True if enabled else None
    return {
        "s3.private": (private, "aws_s3_bucket_public_access_block.app"),
        "s3.name": (bucket_name, "aws_s3_bucket.app"),
        "s3.versioning": (versioning_enabled, f"{S3_VERSIONING}.app"),
    }


def report_checks(document: dict, criteria: list[dict]) -> list[dict]:
    """Evaluate the parsed artifact against the frozen requirements."""
    resources = document.get("resource", {})
    variables = document.get("variable", {})
    region = document.get("provider", {}).get("aws", {}).get("region")
    observations = {
        "aws.region": (region, "provider.aws.region"),
        "catalog.workloads": (_workloads(resources, criteria), "resource"),
        "vpc.cidr": (_app_resource(resources, "aws_vpc").get("cidr_block"), "aws_vpc.app.cidr_block"),
        "subnet.isolated": (_isolated_subnet_cidrs(resources), "aws_subnet"),
        **_ec2_observations(resources, variables),
        **_s3_observations(resources, variables),
    }
    checks = []
    for criterion in criteria:
        observed, address = observations[criterion["id"]]
        checks.append(dict(
            criterion,
            status="PASS" if observed == criterion["expected"] else "FAIL",
            evidence={"file": FILE_NAME, "terraform_address": address, "observed": observed},
        ))
    return checks
