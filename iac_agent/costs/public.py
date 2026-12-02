"""Credential-free estimates from the public files behind AWS's pricing pages."""

from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from functools import lru_cache
import gzip
import io
import json
import re
import time
from threading import Lock
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from .aws import PricingError
from ..tracing import observe

WEBSITE = "https://b0.p.awsstatic.com"
PRICE_LIST = "https://pricing.us-east-1.amazonaws.com"
MAX_DOCUMENT = 4 * 1024 * 1024


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


@lru_cache(maxsize=32)
def _cached_document(url, period):
    # No credentials, arbitrary hosts, redirects or user-provided URLs.
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname not in {
        "b0.p.awsstatic.com",
        "pricing.us-east-1.amazonaws.com",
    }:
        raise PricingError("The public price source is not supported.")
    try:
        request = Request(
            url, headers={"Accept": "application/json", "Accept-Encoding": "gzip"}
        )
        with build_opener(NoRedirect()).open(request, timeout=3) as response:
            data = response.read(MAX_DOCUMENT + 1)
            if len(data) > MAX_DOCUMENT:
                raise ValueError("size")
            if data[:2] == b"\x1f\x8b":
                with gzip.GzipFile(fileobj=io.BytesIO(data)) as compressed:
                    data = compressed.read(MAX_DOCUMENT + 1)
            if len(data) > MAX_DOCUMENT:
                raise ValueError("size")
            document = json.loads(data)
            if not isinstance(document, dict):
                raise ValueError("shape")
        return document, datetime.now(timezone.utc).isoformat()
    except Exception:
        raise PricingError(
            "Public AWS prices are temporarily unavailable. Try again later."
        ) from None


def public_document(url):
    return _cached_document(url, int(time.time() // 21600))


def price_number(value):
    number = Decimal(str(value))
    if not number.is_finite() or number < 0:
        raise PricingError("AWS returned an invalid public price.")
    return number


def tier_cost(dimensions, amount, unit):
    tiers = []
    for row in dimensions:
        if row.get("unit") != unit or row.get("appliesTo"):
            continue
        start = price_number(row["beginRange"])
        end = (
            Decimal("Infinity")
            if row["endRange"] == "Inf"
            else price_number(row["endRange"])
        )
        tiers.append((start, end, price_number(row["pricePerUnit"]["USD"])))
    tiers.sort()
    quantity = price_number(amount)
    covered = Decimal(0)
    total = Decimal(0)
    for start, end, rate in tiers:
        if start != covered or end <= start:
            raise PricingError("AWS price tiers are ambiguous or incomplete.")
        used = max(Decimal(0), min(quantity, end) - start)
        total += used * rate
        covered = end
        if quantity <= end:
            return total
    raise PricingError("AWS public prices do not cover this usage quantity.")


class PublicPricing:
    def __init__(self, fetch=public_document):
        self.fetch = fetch

    def _line(self, line, region, fetch=None):
        fetch = fetch or self.fetch
        entry = {**line, "status": "UNPRICED", "monthly_cost": None}
        try:
            if not re.fullmatch(r"[a-z]{2}(?:-[a-z]+)+-\d", region or ""):
                raise PricingError("This AWS region cannot be priced.")
            if line["service"] == "AmazonS3":
                url = (
                    f"{PRICE_LIST}/offers/v1.0/aws/AmazonS3/current/{region}/index.json"
                )
                document, fetched = fetch(url)
                matches = []
                for sku, product in document["products"].items():
                    attributes = {
                        **product.get("attributes", {}),
                        "productFamily": product.get("productFamily"),
                    }
                    if not all(
                        attributes.get(key) == value
                        for key, value in line["filters"].items()
                    ):
                        continue
                    if line["unit"] == "Requests":
                        tier = (
                            "1"
                            if line["filters"].get("group") == "S3-API-Tier1"
                            else "2"
                        )
                        if not re.fullmatch(
                            r"(?:[A-Z0-9]+-)?Requests-Tier" + tier,
                            attributes.get("usagetype", ""),
                        ):
                            continue
                    terms = document["terms"]["OnDemand"].get(sku, {})
                    if len(terms) == 1:
                        term = next(iter(terms.values()))
                        matches.append((sku, term))
                if len(matches) != 1:
                    raise PricingError(
                        "No unique public AWS price matches this resource."
                    )
                sku, term = matches[0]
                cost = tier_cost(
                    term["priceDimensions"].values(), line["amount"], line["unit"]
                )
                publication = document["publicationDate"]
                rate = sku
            else:
                locations, _ = fetch(
                    f"{WEBSITE}/locations/1.0/aws/current/locations.json"
                )
                names = [
                    name
                    for name, item in locations.items()
                    if item.get("code") == region and item.get("type") == "AWS Region"
                ]
                if len(names) != 1:
                    raise PricingError(
                        "No public AWS pricing region matches this resource."
                    )
                location = names[0]
                if line["filters"].get("productFamily") == "Compute Instance":
                    system = line["filters"]["operatingSystem"]
                    if system not in {"Linux", "Windows"}:
                        raise PricingError(
                            "This operating system needs a separate price estimate."
                        )
                    url = f"{WEBSITE}/pricing/2.0/meteredUnitMaps/ec2/USD/current/ec2-ondemand-without-sec-sel/{quote(location, safe='')}/{system}/index.json"
                    document, fetched = fetch(url)
                    rows = document["regions"][location].values()
                    matches = [
                        row
                        for row in rows
                        if row.get("Instance Type") == line["filters"]["instanceType"]
                        and row.get("Operating System") == system
                        and row.get("Pre Installed S/W") == "NA"
                    ]
                    if len(matches) != 1 or line["unit"] != "Hrs":
                        raise PricingError(
                            "No unique public AWS instance price matches this resource."
                        )
                    item = matches[0]
                elif (
                    line["filters"].get("volumeApiName") == "gp3"
                    and line["unit"] == "GB-Mo"
                ):
                    url = f"{WEBSITE}/pricing/2.0/meteredUnitMaps/ec2/USD/current/ebs.json"
                    document, fetched = fetch(url)
                    item = document["regions"][location][
                        "Storage General Purpose gp3 GB Mo"
                    ]
                else:
                    raise PricingError(
                        "This resource needs a separate public price estimate."
                    )
                if document["manifest"].get("currencyCode") != "USD":
                    raise PricingError("AWS returned an unexpected currency.")
                cost = price_number(item["price"]) * price_number(line["amount"])
                publication = document["manifest"]["hawkFilePublicationDate"]
                rate = item["rateCode"]
            entry.update(
                status="PRICED",
                monthly_cost=str(cost),
                price_source=url,
                price_published_at=publication,
                price_fetched_at=fetched,
                rate_code=rate,
            )
        except PricingError as error:
            entry["reason"] = str(error)
        except (KeyError, TypeError, ValueError, InvalidOperation):
            entry["reason"] = "The public AWS price format could not be verified."
        return entry

    @observe('pricing.public.lookup', 'tool')
    def estimate(self, plan):
        # Share both successful and failed reads within one estimate. In particular,
        # three S3 lines must not download/retry the same regional catalog three times.
        documents, lock = {}, Lock()
        def fetch_once(url):
            with lock:
                owner = url not in documents
                if owner:
                    documents[url] = Future()
                future = documents[url]
            if owner:
                try:
                    future.set_result(self.fetch(url))
                except PricingError as error:
                    future.set_exception(error)
                except Exception:
                    future.set_exception(PricingError('Public AWS prices are temporarily unavailable. Try again later.'))
            return future.result()
        with ThreadPoolExecutor(max_workers=3) as executor:
            lines = list(
                executor.map(
                    lambda line: self._line(line, plan["region"], fetch_once), plan["lines"]
                )
            )
        priced = [line for line in lines if line["status"] == "PRICED"]
        return {
            **plan,
            "provider": "aws-public",
            "lines": lines,
            "estimated_at": datetime.now(timezone.utc).isoformat(),
            "status": "PARTIAL" if priced else "UNAVAILABLE",
            "monthly_subtotal": str(
                sum((Decimal(line["monthly_cost"]) for line in priced), Decimal(0))
            )
            if priced
            else None,
            "message": "Public AWS On-Demand prices. AWS sign-in is not required."
            if priced
            else "Public AWS prices could not be loaded. Try again later.",
            "assumptions": [
                *plan["assumptions"],
                "Public list prices are calculated per resource; account-wide tier aggregation and negotiated discounts are not included.",
            ],
        }
