"""Public pricing contract: no AWS credentials, tier accuracy and explicit omissions."""

import gzip
import io
import json
from decimal import Decimal
import unittest
from unittest.mock import Mock, patch
from iac_agent.costs.aws import PricingError
from iac_agent.costs.public import PublicPricing, _cached_document, tier_cost

DATE = "2026-12-01T00:00:00Z"


def dimension(start="0", end="Inf", rate=".025", unit="GB-Mo"):
    return {
        "beginRange": start,
        "endRange": end,
        "unit": unit,
        "pricePerUnit": {"USD": rate},
        "appliesTo": [],
    }


def line(service="AmazonS3", unit="GB-Mo"):
    return {
        "key": "L0",
        "address": "aws_s3_bucket.app",
        "label": "S3 storage",
        "service": service,
        "amount": 100,
        "unit": unit,
        "filters": {
            "regionCode": "ap-southeast-1",
            "productFamily": "Storage",
            "volumeType": "Standard",
        },
    }


def plan(lines):
    return {
        "region": "ap-southeast-1",
        "lines": lines,
        "assumptions": [],
        "monthly_subtotal": None,
    }


def s3_document():
    return {
        "publicationDate": DATE,
        "products": {
            "SKU": {
                "productFamily": "Storage",
                "attributes": {
                    "regionCode": "ap-southeast-1",
                    "volumeType": "Standard",
                },
            }
        },
        "terms": {
            "OnDemand": {"SKU": {"term": {"priceDimensions": {"rate": dimension()}}}}
        },
    }


class PublicPricingTests(unittest.TestCase):
    def test_parallel_lines_share_one_catalog_fetch_including_failure(self):
        rows = [{**line(), 'key': f'L{index}'} for index in range(3)]
        fetch = Mock(return_value=(s3_document(), DATE))
        result = PublicPricing(fetch).estimate(plan(rows))
        self.assertEqual(1, fetch.call_count)
        self.assertEqual('7.500', result['monthly_subtotal'])
        for failure in [PricingError('temporarily unavailable'), RuntimeError('private upstream detail')]:
            with self.subTest(failure=type(failure).__name__):
                fetch = Mock(side_effect=failure)
                result = PublicPricing(fetch).estimate(plan(rows))
                self.assertEqual(1, fetch.call_count)
                self.assertEqual('UNAVAILABLE', result['status'])
                self.assertIsNone(result['monthly_subtotal'])
                self.assertNotIn('private upstream detail', json.dumps(result))

    def test_s3_prices_include_publication_and_source_without_sdk(self):
        fetch = Mock(return_value=(s3_document(), DATE))
        result = PublicPricing(fetch).estimate(plan([line()]))
        self.assertEqual("2.500", result["monthly_subtotal"])
        self.assertEqual("aws-public", result["provider"])
        row = result["lines"][0]
        self.assertEqual(DATE, row["price_published_at"])
        self.assertTrue(
            row["price_source"].startswith("https://pricing.us-east-1.amazonaws.com/")
        )

    def test_storage_tiers_are_applied_progressively_and_zero_is_a_valid_price(self):
        tiers = [dimension(end="51200"), dimension("51200", "Inf", ".024")]
        self.assertEqual(Decimal("1491.200"), tier_cost(tiers, 60000, "GB-Mo"))
        self.assertEqual(Decimal(0), tier_cost(tiers, 0, "GB-Mo"))
        for tiers in [
            [dimension("1")],
            [dimension(end="10"), dimension("5")],
            [dimension(rate="NaN")],
            [dimension(rate="-1")],
        ]:
            with self.assertRaises((PricingError, ValueError)):
                tier_cost(tiers, 100, "GB-Mo")

    def test_missing_or_ambiguous_prices_never_become_zero(self):
        document = s3_document()
        document["products"]["DUPLICATE"] = document["products"]["SKU"]
        document["terms"]["OnDemand"]["DUPLICATE"] = document["terms"]["OnDemand"][
            "SKU"
        ]
        result = PublicPricing(lambda _: (document, DATE)).estimate(plan([line()]))
        self.assertIsNone(result["monthly_subtotal"])
        self.assertIsNone(result["lines"][0]["monthly_cost"])
        self.assertEqual("UNAVAILABLE", result["status"])

    def test_ec2_and_ebs_match_explicit_region_instance_and_operating_system(self):
        instance = {
            "Instance Type": "t3.micro",
            "Operating System": "Linux",
            "Pre Installed S/W": "NA",
            "price": ".0132",
            "rateCode": "EC2",
        }
        metadata = {
            "manifest": {"currencyCode": "USD", "hawkFilePublicationDate": DATE}
        }

        def fetch(url):
            if "/locations/" in url:
                return {
                    "Asia Pacific (Singapore)": {
                        "code": "ap-southeast-1",
                        "type": "AWS Region",
                    }
                }, DATE
            if url.endswith("ebs.json"):
                return {
                    **metadata,
                    "regions": {
                        "Asia Pacific (Singapore)": {
                            "Storage General Purpose gp3 GB Mo": {
                                "price": ".096",
                                "rateCode": "EBS",
                            }
                        }
                    },
                }, DATE
            return {
                **metadata,
                "regions": {"Asia Pacific (Singapore)": {"instance": instance}},
            }, DATE

        compute = {
            **line("AmazonEC2", "Hrs"),
            "amount": 730,
            "filters": {
                "productFamily": "Compute Instance",
                "instanceType": "t3.micro",
                "operatingSystem": "Linux",
            },
        }
        disk = {
            **line("AmazonEC2"),
            "key": "L1",
            "amount": 20,
            "filters": {"volumeApiName": "gp3"},
        }
        result = PublicPricing(fetch).estimate(plan([compute, disk]))
        self.assertEqual(Decimal("11.556"), Decimal(result["monthly_subtotal"]))
        self.assertTrue(all(row["status"] == "PRICED" for row in result["lines"]))

    def test_bad_region_is_rejected_before_any_network_call(self):
        fetch = Mock()
        result = PublicPricing(fetch).estimate(
            {**plan([line()]), "region": "../../private"}
        )
        fetch.assert_not_called()
        self.assertEqual("UNAVAILABLE", result["status"])

    def test_public_fetch_decompresses_bounds_caches_and_never_sends_authorization(
        self,
    ):
        _cached_document.cache_clear()
        opener = Mock()
        opener.open.side_effect = lambda *_args, **_kwargs: io.BytesIO(
            gzip.compress(b'{"price":"0.025"}')
        )
        with patch("iac_agent.costs.public.build_opener", return_value=opener):
            url = "https://pricing.us-east-1.amazonaws.com/test.json"
            self.assertEqual("0.025", _cached_document(url, 1)[0]["price"])
            _cached_document(url, 1)
            self.assertEqual(1, opener.open.call_count)
            self.assertFalse(opener.open.call_args.args[0].has_header("Authorization"))
            opener.open.side_effect = lambda *_args, **_kwargs: io.BytesIO(b"x" * 100)
            with patch("iac_agent.costs.public.MAX_DOCUMENT", 32):
                with self.assertRaises(PricingError):
                    _cached_document(url, 2)
        with self.assertRaises(PricingError):
            _cached_document("http://127.0.0.1/private", 1)
        _cached_document.cache_clear()
