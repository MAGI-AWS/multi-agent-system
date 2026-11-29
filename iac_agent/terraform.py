"""Select catalog templates and render them as native Terraform HCL."""

import hashlib
import json
import re

from .catalog import BUCKET_PREFIX, BUCKET_VARIABLE, INSTANCE_TYPES, REGIONS, valid_bucket
from .hcl import render_hcl
from .providers import AgentError


PROVIDER_VERSION = "6.36.0"
FILE_NAME = "main.tf"
PUBLIC_ACCESS_FLAGS = ("block_public_acls", "block_public_policy", "ignore_public_acls", "restrict_public_buckets")
TERRAFORM_SETTINGS = {
    "required_version": ">= 1.6.0, < 2.0.0",
    "required_providers": {"aws": {"source": "hashicorp/aws", "version": f"= {PROVIDER_VERSION}"}},
}
TOPOLOGIES = {
    (True, False, False): "isolated_network",
    (True, True, False): "isolated_ec2",
    (True, False, True): "isolated_network_s3",
    (True, True, True): "isolated_ec2_s3",
    (False, False, True): "private_s3",
}
BINDING_KEYS = {
    "region", "vpc_cidr", "subnet_cidrs", "ec2_subnet_index", "instance_type", "ami", "bucket_name",
    "versioning", "assign_public_ipv4",
}


def json_text(data) -> str:
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def design_for(spec: dict) -> dict:
    return {"topology": TOPOLOGIES[tuple(spec[k] for k in ("vpc", "ec2", "s3"))],
            "ec2_subnet_index": spec["ec2_subnet_index"]}


def validate_design(design: dict, spec: dict) -> None:
    if (set(design) != {"topology", "ec2_subnet_index"}
            or type(design.get("ec2_subnet_index")) is not type(spec["ec2_subnet_index"])
            or design != design_for(spec)):
        raise AgentError("MODEL_OUTPUT_INVALID", "Thiết kế chưa khớp topology và subnet trong DoD.")


def bindings_for(spec: dict) -> dict:
    return {key: spec[key] for key in sorted(BINDING_KEYS - {"assign_public_ipv4"})} | {"assign_public_ipv4": False}


def validate_bindings(bindings: dict, spec: dict) -> None:
    def invalid():
        raise AgentError("MODEL_OUTPUT_INVALID", "Thông số Coder trả về nằm ngoài schema của mẫu.")

    if set(bindings) != BINDING_KEYS:
        invalid()
    for key, value in bindings_for(spec).items():
        if type(bindings[key]) is not type(value):
            invalid()
    if bindings["region"] not in REGIONS:
        invalid()
    subnets = bindings["subnet_cidrs"]
    if len(subnets) > 4 or any(type(cidr) is not str or not re.fullmatch(r"[0-9.]{7,15}/[0-9]{1,2}", cidr)
                              for cidr in subnets):
        invalid()
    cidr = bindings["vpc_cidr"]
    if cidr is not None and not re.fullmatch(r"[0-9.]{7,15}/[0-9]{1,2}", cidr):
        invalid()
    if spec["ec2"]:
        if not 0 <= bindings["ec2_subnet_index"] < len(subnets) or bindings["instance_type"] not in INSTANCE_TYPES:
            invalid()
        if bindings["ami"] != "variable" and not re.fullmatch(r"ami-[0-9a-f]{8}([0-9a-f]{9})?", bindings["ami"]):
            invalid()
    bucket = bindings["bucket_name"]
    if spec["s3"] and bucket not in {BUCKET_PREFIX, BUCKET_VARIABLE} and not valid_bucket(bucket):
        invalid()


def ref(address: str) -> str:
    return "${" + address + "}"


def render(bindings: dict, spec: dict) -> str:
    validate_bindings(bindings, spec)
    doc = {
        "terraform": TERRAFORM_SETTINGS,
        "provider": {"aws": {"region": bindings["region"]}},
        "resource": {},
    }
    resources = doc["resource"]

    def put(kind, name, attributes):
        resources.setdefault(kind, {})[name] = attributes

    def variable(name, description):
        doc.setdefault("variable", {})[name] = {"type": ref("string"), "description": description}
        return ref(f"var.{name}")

    if spec["vpc"]:
        put("aws_vpc", "app", {"cidr_block": bindings["vpc_cidr"], "enable_dns_support": True})
        put("aws_route_table", "isolated", {"vpc_id": ref("aws_vpc.app.id")})
        for index, cidr in enumerate(bindings["subnet_cidrs"], 1):
            name = f"isolated_{index}"
            put("aws_subnet", name, {"vpc_id": ref("aws_vpc.app.id"), "cidr_block": cidr,
                                    "map_public_ip_on_launch": False, "assign_ipv6_address_on_creation": False})
            put("aws_route_table_association", name, {"subnet_id": ref(f"aws_subnet.{name}.id"),
                                                      "route_table_id": ref("aws_route_table.isolated.id")})
    if spec["ec2"]:
        put("aws_security_group", "app", {"vpc_id": ref("aws_vpc.app.id"), "description": "Isolated EC2",
                                          "ingress": [], "egress": []})
        ami = bindings["ami"] if bindings["ami"] != "variable" else variable("ami_id", "x86_64 AMI in the chosen region.")
        index = bindings["ec2_subnet_index"] + 1
        put("aws_instance", "app", {
            "ami": ami, "instance_type": bindings["instance_type"], "subnet_id": ref(f"aws_subnet.isolated_{index}.id"),
            "vpc_security_group_ids": [ref("aws_security_group.app.id")],
            "associate_public_ip_address": bindings["assign_public_ipv4"],
            "metadata_options": {"http_tokens": "required"},
            "root_block_device": {"encrypted": True},
        })
    if spec["s3"]:
        name = bindings["bucket_name"]
        if name == BUCKET_PREFIX:
            bucket = {"bucket_prefix": "iac-agent-"}
        else:
            bucket = {"bucket": variable("bucket_name", "Globally unique S3 bucket name.")
                      if name == BUCKET_VARIABLE else name}
        put("aws_s3_bucket", "app", bucket)
        address = {"bucket": ref("aws_s3_bucket.app.id")}
        put("aws_s3_bucket_public_access_block", "app", address | dict.fromkeys(PUBLIC_ACCESS_FLAGS, True))
        put("aws_s3_bucket_server_side_encryption_configuration", "app", address | {
            "rule": {"apply_server_side_encryption_by_default": {"sse_algorithm": "AES256"}},
        })
        if bindings["versioning"]:
            put("aws_s3_bucket_versioning", "app", address | {"versioning_configuration": {"status": "Enabled"}})
    return render_hcl(doc)
