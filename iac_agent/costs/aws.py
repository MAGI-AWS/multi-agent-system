"""AWS Price List resolves billing dimensions; Pricing Calculator prices monthly usage."""

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json
import math
import os


class PricingError(Exception):
    """A safe-to-display pricing failure, without SDK bodies or credentials."""


class AWSCalculator:
    def __init__(self, products, calculator):
        self.products = products
        self.calculator = calculator

    def _dimension(self, line):
        filters = [{"Type": "TERM_MATCH", "Field": field, "Value": value}
                   for field, value in line["filters"].items()]
        candidates = set()
        token = None
        for _ in range(5):
            kwargs = {"ServiceCode": line["service"], "Filters": filters, "MaxResults": 100}
            if token:
                kwargs["NextToken"] = token
            result = self.products.get_products(**kwargs)
            for text in result.get("PriceList", []):
                product = json.loads(text)
                attributes = product["product"]["attributes"]
                # AWS also groups object-annotation requests into S3-API-Tier1/2.
                # These are distinct billing lines, not ordinary object requests.
                if line["service"] == "AmazonS3" and line["unit"] == "Requests":
                    tier = "1" if line["filters"]["group"] == "S3-API-Tier1" else "2"
                    name = attributes.get("usagetype", "")
                    if name != f"Requests-Tier{tier}" and not name.endswith(f"-Requests-Tier{tier}"):
                        continue
                units = {dimension.get("unit") for term in product.get("terms", {}).get("OnDemand", {}).values()
                         for dimension in term.get("priceDimensions", {}).values()}
                if line["unit"] in units and attributes.get("usagetype") and "operation" in attributes:
                    candidates.add((attributes["usagetype"], attributes["operation"]))
            token = result.get("NextToken")
            if not token:
                break
        if token or len(candidates) != 1:
            raise PricingError("No unique AWS billing dimension matched this line.")
        return next(iter(candidates))

    def estimate(self, plan):
        result = {**plan, "estimated_at": datetime.now(timezone.utc).isoformat(), "lines": []}
        usage = []
        for line in plan["lines"]:
            entry = {**line, "monthly_cost": None, "status": "UNPRICED"}
            try:
                usage_type, operation = self._dimension(line)
                entry.update(usage_type=usage_type, operation=operation)
                usage.append({"serviceCode": line["service"], "usageType": usage_type,
                              "operation": operation, "key": line["key"], "amount": line["amount"]})
            except PricingError as error:
                entry["reason"] = str(error)
            result["lines"].append(entry)
        if not usage:
            result.update(status="UNAVAILABLE", message="No billable usage lines could be resolved for this scenario.")
            return result
        priced = self.calculator.get_usage_lines_estimated_cost(usage=usage, rateType="BEFORE_DISCOUNTS")
        if priced.get("currency") != "USD" or priced.get("rateType") != "BEFORE_DISCOUNTS":
            raise PricingError("AWS returned an unexpected currency or rate type.")
        by_key = {item["key"]: item for item in priced.get("lineItems", [])}
        errors = {item["key"]: item for item in priced.get("errors", [])}
        if len(by_key) != len(priced.get("lineItems", [])) or len(errors) != len(priced.get("errors", [])):
            raise PricingError("AWS returned duplicate usage lines.")
        requested = {item["key"] for item in usage}
        if (set(by_key) | set(errors)) != requested or set(by_key) & set(errors):
            raise PricingError("AWS returned incomplete or unexpected usage lines.")
        subtotal = Decimal("0")
        for line in result["lines"]:
            item = by_key.get(line["key"])
            if item is None:
                line["reason"] = "AWS could not price this usage line."
                continue
            cost = item["estimatedCost"]
            number = Decimal(str(cost["cost"]))
            if (not number.is_finite() or number < 0 or cost.get("currency") != "USD"
                    or cost.get("usageUnit") != line["unit"]
                    or not math.isclose(float(cost["usageAmount"]), line["amount"], rel_tol=1e-9, abs_tol=1e-9)):
                raise PricingError("AWS returned an inconsistent amount, unit or cost.")
            line.update(status="PRICED", monthly_cost=str(number))
            subtotal += number
        if not math.isclose(float(subtotal), float(priced["totalCost"]), rel_tol=1e-7, abs_tol=1e-6):
            raise PricingError("AWS line costs do not match the returned subtotal.")
        if any(line["status"] == "PRICED" for line in result["lines"]):
            # Always partial: traffic, tax and other explicit exclusions remain unpriced.
            result.update(status="PARTIAL", monthly_subtotal=str(subtotal))
        else:
            result.update(status="UNAVAILABLE", message="AWS could not price any usage line.")
        return result


def estimate_configured(plan):
    if not plan["lines"]:
        return {**plan, "status": "UNAVAILABLE", "message": "This configuration has no supported billable usage lines."}
    if os.getenv("IAC_COST_PROVIDER", "disabled") == "aws-public":
        from .public import PublicPricing
        return PublicPricing().estimate(plan)
    if os.getenv("IAC_COST_PROVIDER", "disabled") != "aws-calculator":
        return {**plan, "status": "NOT_CONFIGURED", "message": "AWS Pricing Calculator is not connected. Configure the backend AWS profile and IAC_COST_PROVIDER=aws-calculator."}
    try:
        import boto3
        from botocore.config import Config
        session = boto3.Session(profile_name=os.getenv("AWS_PROFILE") or None)
        config = Config(connect_timeout=3, read_timeout=10, retries={"total_max_attempts": 1})
        products = session.client("pricing", region_name="us-east-1", config=config)
        calculator = session.client("bcm-pricing-calculator", region_name="us-east-1", config=config)
        if not hasattr(calculator, "get_usage_lines_estimated_cost"):
            raise PricingError("Upgrade boto3: this SDK does not support the Pricing Calculator cost API.")
        return AWSCalculator(products, calculator).estimate(plan)
    except ImportError:
        return {**plan, "status": "NOT_CONFIGURED", "message": "Install requirements-costs.txt in the backend environment to connect AWS Pricing Calculator."}
    except PricingError as error:
        message = str(error)
    except (KeyError, TypeError, ValueError, InvalidOperation):
        message = "AWS pricing returned an invalid response; no estimate was accepted."
    except Exception:
        message = "AWS Pricing Calculator is unavailable. Check backend credentials, SDK version and IAM pricing permissions."
    return {**plan, "status": "UNAVAILABLE", "message": message}
