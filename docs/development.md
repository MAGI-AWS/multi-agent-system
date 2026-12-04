# Development guide

## Implemented scope

The first v2 slice provides project import, symbolic topology inspection, immutable
revisions, exact source replacements, source/topology diffs, and draft exports.
It is available through the core API, the web backend's shared API, and a local CLI.
The existing catalog generation workflow continues to serve `/api/v1/runs`.

Studio now owns a separate application conversation and router, delegating only
generation/clarification answers to this workflow. Advice, inspection and monthly
cost use their own paths. See [assistant orchestration](../../app/docs/assistant-orchestration.md)
for modules, API contracts, persistence limits and conversation scenarios.

For the audited status and proposed commercial architecture (telemetry, chat/data,
artifact storage, restore, BYOK and tenant isolation), see
[production-readiness.md](production-readiness.md). Those production features are
not implied by the local project and cost foundations described here.

Imported projects are **not validated infrastructure**. Inspection records
`validation_status: NOT_RUN`. The export is explicitly `draft.zip`; its manifest
records that status. The new project API does not call a model, execute Terraform,
fetch modules, or access AWS. Autonomous editing, verifier jobs, MCP adapters,
clarification/decision flows and web project editing belong to the following slices.

## Structure and dependency rules

```text
iac_agent/
  api.py                      # Composition root and existing run HTTP adapter
  workflow.py                 # Existing catalog generation workflow
  websites/
    intake.py                 # Website intent routing, typed facts and novice-friendly questions
    terraform.py              # Public HTTP server rendering and independent source checks
    workflow.py               # Website profile composition, artifacts and optional costing
  providers.py                # Compatibility exports for existing workflow/Studio imports
  costs/
    planning.py               # Monthly scenarios and Terraform-to-usage mapping
    aws.py                    # Price List lookup and Pricing Calculator adapter
    service.py                # Immutable cost scenarios, idempotency and use cases
    routes.py                 # Shared run cost API
  llm/
    contracts.py              # Model protocol, shared errors and JSON object decoding
    configuration.py          # Environment composition; no network calls during selection
    http.py                   # Shared single-attempt HTTP JSON transport and error policy
    openai_compatible.py      # Chat Completions and DeepSeek adapters
    gemini.py                 # Native Gemini generateContent adapter
    bedrock.py                # Optional Converse and independent Guardrails adapters
  projects/
    domain.py                 # Value objects and expected errors; standard library only
    ports.py                  # Application-owned repository protocol
    importing.py              # Bounded text, directory and ZIP adapters
    indexing.py               # Pinned python-hcl2 adapter and symbolic reference index
    patching.py               # Exact replacements and source/topology diff functions
    diagram.py                # Draw.io export of the inspection graph
    service.py                # Project use cases; repository is injected
    repository.py             # SQLite adapter; append-only revisions and atomic CAS
    routes.py                 # HTTP DTOs, bounded requests, Swagger and error mapping
    __main__.py               # CLI adapter
  evaluation/
    runner.py                 # Independent smoke assertions and report metrics
    __main__.py               # Fixture-by-default evaluation CLI
eval/smoke.json               # Original internal cases, committed with the repository
tests/test_projects.py        # Index, import, revision, concurrency and HTTP contracts
tests/test_evaluation.py      # Grading behavior and explicit live-mode boundary
```

Organize by a working feature, with small modules for responsibilities that already
exist. Avoid empty agent/tool/service scaffolding. Migrate the existing flat run
workflow incrementally; do not rename all legacy modules in the same functional change.

- Domain values do not import FastAPI, SQLite, parser packages or provider adapters.
- Application services depend on ports. HTTP routes do not contain SQL or parsing logic.
- Adapters implement ports; compose them in `api.create_app`, not inside the domain.
- Parsing and patching are separate: never reserialize an imported project just to
  change one field. Keep comments, file layout and unrelated source bytes intact.
- Every new behavior needs a test at its real boundary: parser fixtures, atomic
  repository writes, or actual HTTP. Avoid tests that only assert a mock was called.
- Use type hints, a short module docstring explaining ownership, and comments for
  non-obvious invariants. Document limits and evidence levels alongside the API.

## Website server assistance

`gio toi muon co 1 cai server de chay cai website cua toi` now enters the website
profile and asks about the application, region, starting size and delivery. These
answers persist through the same run/question-set protocol; the UI renders the
server's question wording and offers quick replies for declared choices. The old
isolated-profile verifier is unchanged.

The website renderer creates a new VPC, public subnet, Internet Gateway, explicit
default route/association, HTTP-only security group, encrypted gp3 EC2 root disk,
SSM instance role/profile and instance outputs. It resolves Amazon Linux 2023 x86_64
through AWS's public kernel-6.1 SSM parameter. No AWS resources are created by generation.

Delivery is an explicit user choice: prepare Nginx with a check page for later
application installation, or bootstrap a user-supplied public Docker image on a
user-specified container port. Image/port inputs are validated before constructing
the shell script. It does not invent the user's application/image or claim website
health. `README.md` in the package explains installation, access and remaining work.

Additional requirements stay recorded and block generation until the user explicitly
chooses to defer them. This slice does not implement TLS/domain setup, databases,
multiple instances, inbound SSH, private image credentials or high availability.
It is a supported workload slice, not the final general-purpose architecture planner.

The profile reads rendered HCL back for network, security, compute and SSM checks.
The selected Terraform validation gate still applies; missing required tools block
publication. Catalog mode records Terraform CLI/scanners as skipped. Graph/Draw.io,
manifest/source hashes and monthly cost scenarios use the same published source.
Public IPv4 and other unmapped charges remain excluded from the partial cost subtotal.

Verification for this slice included real `terraform init`/`validate` using Terraform
1.13.5 and pinned AWS provider 6.36.0, with zero errors/warnings, in a temporary local
directory. This was static verification, not a plan/apply or application health test.
The reported Vietnamese prompt also completed a five-turn live DeepSeek regression;
the browser fixture tests cover questions, reload, quick replies, Terraform and graph.

Sources: [AWS public AMI parameters](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/finding-an-ami-parameter-store.html),
[AL2023 kernel parameters](https://docs.aws.amazon.com/linux/al2023/ug/kernel-update.html).

## LLM adapter contract

`llm.contracts.Model` exposes `name` and `generate(prompt, context) -> dict`.
Intake, Planner, Writer and Studio chat share the selected adapter. Keep SDK/protocol
details inside each adapter and environment selection inside `llm.configuration`.
Adapters do not import the workflow, project service, FastAPI or SQLite. The legacy
`providers.py` facade re-exports the same classes, preserving existing imports.

DeepSeek and OpenAI-compatible APIs use Chat Completions; Gemini uses native
`generateContent`, a separate system instruction, a user JSON context and
`responseMimeType=application/json`. It reads only completed candidate text, excluding
thought parts. All adapters reject truncated or non-object JSON. This is a transport
contract: domain validators still decide whether a response meets requirements.

HTTP adapters perform one request and raise `AgentError`. Transient network/408/429/5xx
errors are retryable; authentication failures are not. Response bodies and keys are
excluded from HTTP error messages. The existing workflow allows at most two model
calls per generation operation for transient errors or invalid outputs. Studio chat
retains its own error handling. This change does not add tool calling or per-agent
model selection.

Choose `IAC_LLM_PROVIDER=gemini`, `GEMINI_API_KEY` and an explicit `IAC_MODEL_ID`,
or `IAC_LLM_PROVIDER=deepseek` and `DEEPSEEK_API_KEY` (model ID optional). Put settings
in the entry point's `.env`: core root for core API/CLI, `app/backend/.env` for Studio.
Selection constructs clients without generating content. `IAC_MODEL_MAX_TOKENS`
optionally sets output budgets; provider limits and thinking-token accounting still
apply. A successful adapter call does not imply Terraform validation or deployment.

To add a provider, implement the protocol in a module, register its environment
factory, and add mocked wire/error tests in `tests/test_llm.py`. No workflow changes
are needed. Live evaluation is opt-in through the existing `--live` CLI flag;
unit tests never require a real key.

## Source index semantics

Each node has an address, scope, source file/range, configuration and symbolic flag.
HCL traversal syntax supplies references; a plain string like `"aws_vpc.fake.id"`
is not an edge. `.tf.json` interpolation references and explicit `depends_on` are
supported. Edges point from the referencing declaration to its dependency.

Each source directory is a Terraform scope relative to the common imported parent.
For example `modules/db::aws_db_instance.main` is a source definition, not an expanded
module instance. Modules, module-directory definitions and count/for_each resources
remain symbolic. No code claims actual instance counts or network reachability.
Unresolved references produce warnings; syntax errors and duplicate declarations
produce errors. Valid syntax still does not prove provider-schema correctness.

ZIPs are read in memory. Only `.tf` and `.tf.json` sources enter the project; state,
environment files, hidden/generated directories and unrelated files are ignored.
Unsafe paths, symbolic links and duplicate source paths are rejected. Limits are
100 sources, 512 KB per file, 4 MB total source and 5 MB compressed ZIP.

## Revision contract

A replacement is `{file, before, after}`. `before` must match exactly once in the
original revision. Replacements in one changeset must not overlap. They are applied
from the end of each file so offsets remain valid. A candidate can have parse errors
and still be saved for repair, but remains an explicitly unverified draft.

Writes require `expected_revision`; SQLite checks it and inserts the new revision
in one `BEGIN IMMEDIATE` transaction. Conflicts return `409 STALE_REVISION`.
Previous revisions are unchanged. JSON imports and revision commands support
`Idempotency-Key`; replay returns the original result and conflicting reuse is 409.

The service supplies `owner="local"`; upload JSON cannot select another owner.
Repository access is already owner-scoped, but this is **not multi-user authentication**.
Use the existing API token for local API access. Production identity/authorization
and isolated job runners must be implemented before exposing multiple users.

## Run project inspection

After `./scripts/setup.sh`, from the core repository:

```bash
.venv/bin/python -m iac_agent.projects /path/to/terraform-project \
  --out .iac-agent/inspection
```

A `.tf`, `.tf.json` or `.zip` path also works. Output includes an editable Draw.io
diagram, graph JSON and a ZIP containing the original source plus inspection metadata.
The CLI returns 1 for partial/invalid parsing and still preserves the draft for repair.

## Project HTTP API

Start `.venv/bin/python -m iac_agent`, then open `/docs`, section **Projects**.
The same routes are composed into the Studio backend. Existing token/origin policies
apply to project endpoints too. Requests are processed in FastAPI's thread pool.

| Endpoint | Purpose |
| --- | --- |
| `POST /api/v1/projects` | Import `{name, files: {path: text}}` |
| `POST /api/v1/projects/import-zip?name=...` | Import raw `application/zip` bytes |
| `GET /api/v1/projects/{id}` | Latest revision, sources and inspection |
| `GET /api/v1/projects/{id}/revisions` | Revision metadata/history |
| `GET /api/v1/projects/{id}/revisions/{n}` | Immutable revision snapshot |
| `POST /api/v1/projects/{id}/revisions` | Apply `{expected_revision, edits: [...]}` |
| `GET /api/v1/projects/{id}/revisions/{n}/artifacts/{name}` | Download `architecture.drawio`, `graph.json` or `draft.zip` |

Example import:

```json
{
  "name": "Existing AWS project",
  "files": {
    "main.tf": "resource \"aws_vpc\" \"main\" { cidr_block = \"10.42.0.0/16\" }"
  }
}
```

Example revision:

```json
{
  "expected_revision": 1,
  "edits": [
    {"file": "main.tf", "before": "10.42.0.0/16", "after": "10.50.0.0/16"}
  ]
}
```

## Tests and evaluation

```bash
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python -m iac_agent.evaluation --cases eval/smoke.json
```

The smoke report has separate generation and refusal counts. It is an internal
regression protocol, not a score on public IaC-Eval and not an AWS deployment test.
Default evaluation ignores live model settings. `--live` explicitly selects the
configured workflow and may incur model API charges; expected results are never
passed to the model. Use `--out NEW_FILE.json` to save a report without overwriting.

## Developing both repositories

App setup uses an editable sibling `../multi-agent-system` when present, or the
checkout named by `IAC_AGENT_DIR`. With the app alone, it uses the backend requirements.
This prevents silently testing app changes against an unrelated Git version of core.
For release, select and pin the actual tested core version/commit.

When adding verifier jobs next, add a typed port and an adapter under a verification
feature. Persist tool evidence against a revision hash; do not turn inspection PARSED
into validation PASS. Agents should propose changesets through the application API,
not write directly into the repository or modify the caller's original files.


## Durable execution (2026-12-03)

`RunStore.run_execution` persists a run's budget, job owner/lease and last completed
catalog node checkpoint. The thread pool is bounded by active slots; a dispatcher
loads queued work from SQLite. Workers renew leases and every checkpoint, budget
reservation and result write is fenced by owner/job. A crashed worker's lease can
expire and another process can claim it; late writes by the old worker are rejected.
The same budget survives clarification rounds and restarts. Uncertain time between
an abandoned attempt's last budget save and lease expiry is charged conservatively.

`IAC_RUN_MAX_MODEL_CALLS`, `IAC_RUN_MAX_TOOL_CALLS`, `IAC_RUN_MAX_SECONDS` configure
new run limits; saved run limits are not silently increased after configuration
changes. `IAC_JOB_LEASE_SECONDS` controls leases. Failed/unknown model attempts,
MCP calls, guardrail requests, Terraform tool invocations and pricing-tool calls
consume their corresponding call reservations. This is not measured token billing.
Time is active execution time rather than time spent waiting for the user.

Catalog checkpoints include frozen requirements, next node, design, candidate,
checks and retrieved references. Python and LangGraph use the same checkpoint
contract. A workflow/provider/profile signature change rejects reuse. Completed
nodes are skipped on recovery; an interrupted call may run again within the saved
remaining budget. This does not promise exactly-once external model execution.
A candidate remains in the private checkpoint on failure/budget exhaustion and is
not published as verified artifacts. Website runs retain frozen requirements and
budget, but do not yet checkpoint each website validation/publish step.

SQLite leases coordinate processes using the same local database; they do not add
multi-host SQLite, object storage, cancellation or a production distributed queue.
App Git history still requires one app worker. There is no AWS apply/destroy access.
