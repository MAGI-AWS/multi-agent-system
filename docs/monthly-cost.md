# Monthly cost estimates

The cost feature reads published Terraform and estimates an editable monthly usage
scenario. It does not create AWS resources, execute Terraform, change source, or
change infrastructure validation status. Imported project revisions are not yet
connected to costing; the current endpoints target completed generation runs.

## Public AWS prices without signing in

Set `IAC_COST_PROVIDER=aws-public` on the engine process (or the app in embedded
mode). No AWS profile, IAM key, SDK or AWS sign-in is required. The application
can still require its own workspace login when Supabase Auth is enabled.

The adapter in `iac_agent/costs/public.py` uses the public regional S3 Price List
file and the same public EC2/EBS JSON datasets referenced by the official pricing
pages. It maps region, instance type, Linux/Windows, shared On-Demand usage, gp3
storage, S3 Standard and ordinary tier-1/tier-2 requests. S3 storage tiers are
calculated progressively with Decimal arithmetic. Each accepted line records its
source URL, AWS publication date, fetch timestamp and rate/SKU identifier.

Downloads allow only the two official source hosts, reject redirects, have time
and compressed/decompressed size limits, and cache at most 32 documents for up to
six hours. Website JSON is an upstream format dependency; a schema change or
missing/ambiguous rate leaves that line explicitly unpriced. Missing prices never
become zero. The result remains a partial estimate because explicit exclusions
remain. Pricing is per resource, without account-wide volume aggregation or
negotiated discounts. Changing usage does not change Terraform or its Git version.

The Docker test stack enables this adapter and its smoke test retrieves real S3
prices. Unit tests inject exact public-data shapes and verify tier boundaries,
region/OS/instance matching, failures, decompression, cache and absent auth headers.
A live local check also matched EC2, gp3 and all three S3 lines in Singapore.

Primary sources: [manual public AWS Price List files](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/using-the-aws-price-list-bulk-api-fetching-price-list-files-manually.html),
[EC2 On-Demand pricing](https://aws.amazon.com/ec2/pricing/on-demand/),
[EBS pricing](https://aws.amazon.com/ebs/pricing/),
[S3 pricing](https://aws.amazon.com/s3/pricing/).

## Optional IAM-authenticated AWS Pricing Calculator

Install the optional SDK from the repository used by your entry point:

```bash
# Core repository
uv pip install --python .venv/bin/python -r requirements-costs.txt

# Or, from app/backend when using the sibling core checkout
uv pip install --python .venv/bin/python -r ../../multi-agent-system/requirements-costs.txt
```

Configure an existing AWS credential profile, then add to core `.env` or
`app/backend/.env`, depending on the running entry point:

```dotenv
IAC_COST_PROVIDER=aws-calculator
AWS_PROFILE=your-pricing-profile
```

IAM roles and the standard AWS SDK credential chain also work; omit `AWS_PROFILE`
when using those. Restart the backend after changing configuration. LLM keys do
not authenticate AWS API requests. The server, rather than the browser, holds AWS
credentials. No credentials are included in estimates or error responses.

The profile/role needs these read actions on `Resource: "*"`:

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Action": [
      "pricing:GetProducts",
      "bcm-pricing-calculator:GetUsageLinesEstimatedCost"
    ],
    "Resource": "*"
  }]
}
```

This implementation discovers regional billing usage types and operations with
[AWS Price List GetProducts](https://docs.aws.amazon.com/aws-cost-management/latest/APIReference/API_pricing_GetProducts.html),
then calls [Pricing Calculator GetUsageLinesEstimatedCost](https://docs.aws.amazon.com/cli/latest/reference/bcm-pricing-calculator/get-usage-lines-estimated-cost.html)
with `rateType=BEFORE_DISCOUNTS`. Both API clients use `us-east-1`; each product's
`regionCode` selects the infrastructure region. It does not create saved workload
or bill estimates. Review permissions in the
[Pricing Calculator authorization reference](https://docs.aws.amazon.com/service-authorization/latest/reference/list_bcm-pricing-calculator.html).

## Supported mapping and assumptions

The initial scenario uses 730 running hours per EC2, Linux, a 20 GiB gp3 root disk
when Terraform does not declare its size/type, and per S3 bucket: 100 GiB average
S3 Standard storage, 1,000 tier-1 requests and 10,000 tier-2 requests each month.
These are illustrative editable inputs, not observations or promises. Their labels
and assumptions are displayed alongside the estimate.

- EC2: statically declared instance types, shared On-Demand tenancy and Linux/Windows
  scenario selection. The actual AMI and license must match that selection. Symbolic
  instance counts, launch templates and other purchase/tenancy settings are omitted.
- Root EBS: gp3 storage. An explicit Terraform volume size overrides the scenario's
  assumed size. Storage is charged for a full scenario month even when EC2 running
  hours are zero; disk deletion timing is not modeled. Additional IOPS/throughput,
  extra volumes and unsupported volume types are excluded.
- S3: Standard storage and ordinary tier-1/tier-2 requests. Stored GiB should include
  retained versions. Annotation request products are excluded from the ordinary
  request mapping, even when AWS gives them the same pricing group.
- VPC, subnet, route table and security-group declarations have no mapped usage
  lines. This does not imply network traffic or connected services are free.

Every monetary result is a **partial monthly subtotal in USD**, not a full bill.
Tax, Support, account discounts/commitments, Free Tier/credits, transfer, snapshots,
CPU surplus credits and other listed services/usage are excluded. Unsupported or
unresolved resources are listed explicitly. A failed lookup is `Not priced`, never
silently zero. AWS response units, quantities, currency, keys and subtotals must
agree before prices are accepted. A real zero cost remains distinct from no price.

The Open AWS Calculator link opens the public calculator homepage. It is neither
a saved estimate nor a prefilled calculator URL. Users can use the downloaded
scenario and breakdown to enter matching usage in the public calculator. This
feature does not publish public estimate links.

## API and persistence

Existing API origin/token policies apply. Swagger includes the request schema.

| Endpoint | Behavior |
| --- | --- |
| `GET /api/v1/runs/{id}/cost` | Latest saved scenario for the Terraform hash, initial exported scenario, or a plan for an older run |
| `POST /api/v1/runs/{id}/cost` | Estimate `{usage: {...}}`, save the result and return it; supports `Idempotency-Key` |

```json
{
  "usage": {
    "monthly_hours": 730,
    "operating_system": "Linux",
    "root_disk_gb": 20,
    "s3_storage_gb": 100,
    "s3_put_requests": 1000,
    "s3_get_requests": 10000
  }
}
```

New generations export the initial scenario as `monthly-cost.json`, included in
the artifact manifest and Terraform ZIP. Subsequent user calculations are stored
as immutable rows in `monthly_cost_estimates` in the same SQLite database. They do
not change run versions, source, or original exported artifacts. The cost tab's
download exports its current saved scenario. Follow-up LLM chat receives that same
latest cost evidence and is instructed not to invent prices.

Statuses are `NOT_ESTIMATED`, `NOT_CONFIGURED`, `UNAVAILABLE`, and `PARTIAL`.
`monthly_subtotal` is null until at least one line has a validated AWS price.
Keep provider disabled with `IAC_COST_PROVIDER=disabled` for offline development.
Optional cost errors do not fail a successful infrastructure generation. Server
startup and viewing an existing saved estimate do not make AWS pricing requests.

## Modules and verification

`costs/planning.py` owns scenario validation and mapping. `costs/aws.py` owns AWS
transport, product resolution and response validation. `costs/service.py` owns
saved scenarios and use cases; `costs/routes.py` exposes the HTTP boundary.
`MonthlyCost.tsx` owns the editable cost view, separate from Terraform rendering.

Run core tests with `requirements-costs.txt` installed to include the AWS SDK
Stubber contract test. Other tests work without the optional SDK. Browser tests
use fixture infrastructure and disable AWS pricing, so they never call AWS or an
LLM. A live numeric Calculator integration check requires an authorized AWS profile;
mocked tests and public price-list mapping checks alone do not establish that it works
against a particular AWS account's permissions or pricing preferences.
