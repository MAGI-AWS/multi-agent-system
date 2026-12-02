"""Public documentation retrieval and explicit AWS-account read verification."""

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import datetime, timezone
import json
import os
import re

from .client import McpEndpoint, KnowledgeError
from ..terraform import PROVIDER_VERSION


class KnowledgeService:
    def __init__(self, endpoints):
        self.endpoints = endpoints

    def status(self):
        names = ["terraform", "aws-knowledge", "aws-api"]
        with ThreadPoolExecutor(max_workers=3) as executor:
            futures = {
                name: executor.submit(endpoint.probe)
                for name, endpoint in self.endpoints.items()
            }
            checks = [
                futures[name].result()
                if name in futures
                else {
                    "id": name,
                    "configured": False,
                    "status": "not_configured",
                    "account_verified": False,
                }
                for name in names
            ]
        return {"checked_at": datetime.now(timezone.utc).isoformat(), "checks": checks}

    def references(self, spec):
        # Only public service names are sent to documentation servers, never user prompts/source or credentials.
        services = [
            name
            for name, key in [
                ("Amazon VPC", "vpc"),
                ("Amazon EC2", "ec2"),
                ("Amazon S3", "s3"),
            ]
            if spec.get(key)
        ]
        query = " ".join(services) + " private access security versioning"
        sources = []
        errors = []
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = {}
            if "aws-knowledge" in self.endpoints:
                futures["aws-knowledge"] = executor.submit(
                    copy_context().run, self.endpoints["aws-knowledge"].request,
                    "search_documentation",
                    {"search_phrase": query, "limit": 3},
                )
            if "terraform" in self.endpoints:
                # A single specific resource keeps retrieval small and provider-scoped.
                resource = (
                    "aws_s3_bucket"
                    if spec.get("s3")
                    else "aws_instance"
                    if spec.get("ec2")
                    else "aws_vpc"
                )
                futures["terraform"] = executor.submit(
                    copy_context().run, self.endpoints["terraform"].request,
                    "search_provider_docs",
                    {
                        "provider_name": "aws",
                        "provider_namespace": "hashicorp",
                        "service_slug": resource,
                        "provider_version": PROVIDER_VERSION,
                        "provider_document_type": "resources",
                    },
                )
            for name, future in futures.items():
                try:
                    value = future.result()
                    sources.append(
                        {
                            "source": name,
                            "text": value["text"][:12000],
                            "trust": "reference_data_only",
                        }
                    )
                except KnowledgeError as error:
                    errors.append({"source": name, "code": error.code})
        return {"sources": sources, "errors": errors, "queried_services": services}

    def aws_identity(self):
        if "aws-api" not in self.endpoints:
            raise KnowledgeError("MCP_NOT_CONFIGURED")
        value = self.endpoints["aws-api"].request(
            "call_aws", {"cli_command": "aws sts get-caller-identity"}
        )
        structured = value.get("structured")
        if structured is None:
            try:
                structured = json.loads(value["text"])
            except (ValueError, TypeError):
                structured = {}

        def find(item):
            if isinstance(item, dict):
                if re.fullmatch(r"\d{12}", str(item.get("Account", ""))):
                    return {
                        key: str(item[key])[:512]
                        for key in ["Account", "Arn", "UserId"]
                        if key in item
                    }
                for child in item.values():
                    result = find(child)
                    if result:
                        return result
            elif isinstance(item, list):
                for child in item:
                    result = find(child)
                    if result:
                        return result
            elif isinstance(item, str):
                try:
                    return find(json.loads(item))
                except (ValueError, TypeError, RecursionError):
                    pass
            return None

        identity = find(structured)
        if not identity:
            raise KnowledgeError("AWS_IDENTITY_UNVERIFIED")
        return {
            "verified": True,
            "identity": identity,
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }


def configured_knowledge():
    endpoints = {}
    for name, key in [
        ("terraform", "TERRAFORM"),
        ("aws-knowledge", "AWS_KNOWLEDGE"),
        ("aws-api", "AWS_API"),
    ]:
        value = os.getenv("IAC_MCP_" + key + "_URL", "").strip()
        if value:
            endpoints[name] = McpEndpoint(name, value)
    return KnowledgeService(endpoints)
