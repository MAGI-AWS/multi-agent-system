from contextlib import contextmanager, redirect_stdout
import io
import json
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

import uvicorn

from iac_agent.api import create_app
from iac_agent.catalog import compile_dod, fixture_intake, parse_intake, ready
from iac_agent.cli import main as run_cli
from iac_agent.hcl import load_hcl
from iac_agent.providers import Bedrock, BedrockGuardrail, DeepSeek, AgentError, configured_providers
from iac_agent.review import report_checks
from iac_agent.service import RunService, RunStore
from iac_agent.terraform import bindings_for, design_for, ref, render, sha256
from iac_agent.workflow import Workflow

REQUEST = (
    "Ở Singapore, tạo VPC 10.42.0.0/16, subnet private 10.42.1.0/24, "
    "EC2 t3.micro không public IP, không inbound và không NAT. S3 private độc lập, bật versioning."
)


def local_run(request=REQUEST, answers=None, workflow=None):
    return (workflow or Workflow()).run(request, answers or [], lambda *_: None)


class WorkflowTests(unittest.TestCase):
    def test_clear_request_publishes_consistent_artifacts(self):
        result = local_run()
        self.assertEqual("SUCCEEDED", result["status"])
        files = result["files"]
        self.assertNotIn("main.tf.json", files)
        doc = load_hcl(files["main.tf"])
        self.assertFalse(doc["resource"]["aws_instance"]["app"]["associate_public_ip_address"])
        self.assertEqual("Enabled", doc["resource"]["aws_s3_bucket_versioning"]["app"]["versioning_configuration"]["status"])
        graph = json.loads(files["graph.json"])
        self.assertEqual(result["report"]["candidate_sha256"], graph["candidate_sha256"])
        self.assertEqual("magi-aws.drawio.v1", graph["standard"])
        self.assertEqual(graph["standard"], json.loads(files["manifest.json"])["architecture_standard"])
        nodes = {node["id"]: node for node in graph["nodes"]}
        self.assertEqual("region", nodes["aws_s3_bucket.app"]["parent"])
        self.assertEqual("aws_subnet.isolated_1", nodes["aws_instance.app"]["parent"])
        xml = ET.fromstring(files["architecture.drawio"])
        self.assertEqual({"architecture_standard": graph["standard"], "terraform_sha256": graph["candidate_sha256"]},
                         json.loads(xml.attrib["vars"]))
        cells = {cell.attrib["id"]: cell.attrib for cell in xml.iter("mxCell")}
        self.assertIn("grIcon=mxgraph.aws4.group_aws_cloud_alt", cells["cloud"]["style"])
        self.assertIn("ap-southeast-1", cells["cloud"]["value"])
        self.assertEqual("cloud", cells["region"]["parent"])
        self.assertIn("grIcon=mxgraph.aws4.group_vpc2", cells["aws_vpc.app"]["style"])
        self.assertIn("resIcon=mxgraph.aws4.s3", cells["aws_s3_bucket.app"]["style"])
        self.assertEqual("aws_subnet.isolated_1", cells["aws_instance.app"]["parent"])
        relations = [edge for edge in graph["edges"] if edge["kind"] != "contains"]
        self.assertEqual({
            ("aws_subnet.isolated_1", "aws_route_table.isolated", "subnet_id, route_table_id"),
            ("aws_instance.app", "aws_security_group.app", "vpc_security_group_ids"),
        }, {(edge["from"], edge["to"], edge["evidence"]["field"]) for edge in relations})
        connectors = [cell for cell in cells.values() if cell.get("edge") == "1"]
        self.assertEqual({(edge["from"], edge["to"]) for edge in relations},
                         {(cell["source"], cell["target"]) for cell in connectors})
        self.assertTrue(all("edgeStyle=orthogonalEdgeStyle" in cell["style"] and "dashed=1" in cell["style"]
                            for cell in connectors))
        checks = {check["id"]: check for check in result["report"]["checks"]}
        self.assertEqual("PASS", checks["terraform.hcl"]["status"])
        self.assertEqual("SKIPPED", checks["terraform.validate"]["status"])

    def test_questions_only_for_unresolved_decisions(self):
        request = "Tạo EC2 trong subnet private, chưa rõ ai truy cập. Thêm S3 private."
        waiting = local_run(request)
        self.assertEqual("WAITING_FOR_INPUT", waiting["status"])
        self.assertEqual(["region", "ec2_access"], [q["id"] for q in waiting["questions"]])
        one = [{"question_id": "region", "value": "Singapore"}]
        self.assertEqual(["ec2_access"], [q["id"] for q in local_run(request, one)["questions"]])
        both = one + [{"question_id": "ec2_access", "value": "Máy cô lập, không inbound, không NAT."}]
        self.assertEqual("SUCCEEDED", local_run(request, both)["status"])

    def test_catalog_regression_for_seed_prompts(self):
        path = Path(__file__).resolve().parents[2] / "eval" / "seed-vi.jsonl"
        if not path.is_file():
            self.skipTest("Workspace benchmark fixture is unavailable in standalone repo")
        for case in map(json.loads, path.read_text(encoding="utf-8").splitlines()):
            if case["profile"] != "mvp_static" or case["kind"] not in {"complete", "clarify", "unsupported"}:
                continue
            with self.subTest(case=case["id"]):
                expected = case["expected"]
                if case["kind"] == "unsupported":
                    with self.assertRaises(AgentError) as err:
                        local_run(case["prompt"])
                    self.assertEqual(expected["reason_code"], err.exception.code)
                    continue
                result = local_run(case["prompt"])
                self.assertEqual(expected["status"], result["status"])
                if case["kind"] == "complete":
                    continue
                batches = expected["answers"]
                if isinstance(batches, dict):
                    batches = [batches]
                answers = []
                for batch, status in zip(batches, expected["statuses_after_answers"], strict=True):
                    self.assertTrue(set(batch) <= {q["id"] for q in result["questions"]})
                    answers.extend({"question_id": key, "value": value} for key, value in batch.items())
                    result = local_run(case["prompt"], answers)
                    self.assertEqual(status, result["status"])

    def test_reviewer_blocks_public_ip_and_incorrect_bucket_reference(self):
        spec, _, _ = ready(*parse_intake(fixture_intake(REQUEST, [])))
        candidate = render(bindings_for(spec) | {"assign_public_ipv4": True}, spec)
        candidate = candidate.replace("bucket                  = aws_s3_bucket.app.id",
                                      'bucket                  = "wrong-bucket"')
        report = report_checks(load_hcl(candidate), compile_dod(spec))
        failed = {check["id"] for check in report if check["status"] == "FAIL"}
        self.assertEqual({"ec2.isolated", "s3.private"}, failed)

    def test_workflow_repairs_once_using_reviewer_evidence(self):
        model = Mock(name="fake-adapter")
        model.name = "fake"
        original = fixture_intake(REQUEST, [])
        spec, _, _ = ready(*parse_intake(original))
        correct = bindings_for(spec)
        model.generate.side_effect = [original, {"topology": "isolated_ec2_s3", "ec2_subnet_index": 0},
                                      correct | {"assign_public_ipv4": True}, correct]
        result = local_run(workflow=Workflow(model=model))
        self.assertEqual("SUCCEEDED", result["status"])
        self.assertEqual(2, result["report"]["attempts"])
        diagnostics = model.generate.call_args.args[1]["diagnostics"]
        self.assertIn("ec2.isolated", [item["id"] for item in diagnostics if item["status"] == "FAIL"])
        self.assertEqual(4, model.generate.call_count)

    def test_wrong_ec2_subnet_returns_to_planner(self):
        model = Mock(name="fake-adapter")
        model.name = "fake"
        original = fixture_intake(REQUEST, [])
        original["facts"].update(subnet_cidrs=["10.42.1.0/24", "10.42.2.0/24"], ec2_subnet_cidr="10.42.1.0/24")
        spec, _, _ = ready(*parse_intake(original))
        design = design_for(spec)
        correct = bindings_for(spec)
        model.generate.side_effect = [original, design, correct | {"ec2_subnet_index": 1}, design, correct]
        result = local_run(workflow=Workflow(model=model))
        self.assertEqual("SUCCEEDED", result["status"])
        self.assertEqual(2, result["report"]["attempts"])
        prompt, context = model.generate.call_args_list[3].args
        self.assertIn("Planner Agent", prompt)
        self.assertIn("ec2.subnet_cidr", [item["id"] for item in context["diagnostics"] if item["status"] == "FAIL"])
        instance = load_hcl(result["files"]["main.tf"])["resource"]["aws_instance"]["app"]
        self.assertEqual(ref("aws_subnet.isolated_1.id"), instance["subnet_id"])

    def test_required_tooling_blocks_publication_when_missing(self):
        result = local_run(workflow=Workflow(validation="terraform"))
        self.assertEqual("FAILED", result["status"])
        self.assertEqual("VALIDATOR_UNAVAILABLE", result["error"]["code"])
        self.assertNotIn("files", result)

    def test_replay_preserves_the_dod_already_committed(self):
        updates = {}

        def update(stage, values=None):
            updates.update(values or {})

        result = Workflow().run(REQUEST, [], update)
        self.assertEqual("SUCCEEDED", result["status"])
        self.assertIn("requirements", updates)
        replayed = Workflow().run("Tạo S3 public ở Tokyo", [], update, frozen=updates["requirements"])
        self.assertEqual(result["report"]["candidate_sha256"], replayed["report"]["candidate_sha256"])

    def test_fixture_rejects_an_explicit_public_bucket(self):
        with self.assertRaises(AgentError) as err:
            local_run("Tạo S3 public ở Tokyo.")
        self.assertEqual("UNSUPPORTED_REQUIREMENT", err.exception.code)
        self.assertEqual("SUCCEEDED", local_run("Tạo S3 Public Access Block cho bucket ở Tokyo.")["status"])

    def test_s3_only_diagram_has_no_network_arrows(self):
        result = local_run("Tạo S3 private ở Singapore.")
        graph = json.loads(result["files"]["graph.json"])
        self.assertEqual([{"id": "aws_s3_bucket.app", "type": "s3", "parent": "region"}], graph["nodes"])
        self.assertEqual([], graph["edges"])
        xml = ET.fromstring(result["files"]["architecture.drawio"])
        self.assertIsNone(xml.find(".//mxCell[@edge='1']"))


class ProviderTests(unittest.TestCase):
    def test_deepseek_json_mode(self):
        body = {"choices": [{"finish_reason": "stop", "message": {"content": '{"facts": {}}'}}]}
        with patch("urllib.request.urlopen", return_value=io.BytesIO(json.dumps(body).encode())) as call:
            self.assertEqual({"facts": {}}, DeepSeek("dummy-token", "configured-model").generate("return JSON", {"x": 1}))
        request = call.call_args.args[0]
        self.assertEqual("https://api.deepseek.com/chat/completions", request.full_url)
        self.assertEqual({"type": "json_object"}, json.loads(request.data)["response_format"])

    def test_openai_compatible_provider_configuration(self):
        settings = {"IAC_LLM_PROVIDER": "openai-compatible", "IAC_LLM_BASE_URL": "https://models.example/v1/",
                    "IAC_LLM_API_KEY": "test-token", "IAC_MODEL_ID": "custom-model", "IAC_LLM_JSON_MODE": "0"}
        body = {"choices": [{"finish_reason": "stop", "message": {"content": '{"facts": {}}'}}]}
        with patch.dict("os.environ", settings, clear=True):
            model, guardrail = configured_providers()
        self.assertIsNone(guardrail)
        with patch("urllib.request.urlopen", return_value=io.BytesIO(json.dumps(body).encode())) as call:
            self.assertEqual({"facts": {}}, model.generate("return JSON", {"x": 1}))
        request = call.call_args.args[0]
        self.assertEqual("https://models.example/v1/chat/completions", request.full_url)
        self.assertEqual("Bearer test-token", request.get_header("Authorization"))
        payload = json.loads(request.data)
        self.assertEqual("custom-model", payload["model"])
        self.assertNotIn("response_format", payload)

    def test_bedrock_converse_and_guardrail(self):
        client = Mock()
        client.converse.return_value = {
            "stopReason": "end_turn", "output": {"message": {"content": [{"text": '{"facts": {}}'}]}},
        }
        self.assertEqual({"facts": {}}, Bedrock(client, "configured-id").generate("return JSON", {"x": 1}))
        self.assertEqual("configured-id", client.converse.call_args.kwargs["modelId"])
        client.apply_guardrail.return_value = {"action": "GUARDRAIL_INTERVENED"}
        with self.assertRaises(AgentError) as err:
            BedrockGuardrail(client, "guardrail-id", "1").check("input")
        self.assertEqual("INPUT_BLOCKED", err.exception.code)


class CLITests(unittest.TestCase):
    def test_offline_questions_and_artifact_export(self):
        prompt = "Tạo S3 private, cần lấy lại file bị ghi đè."
        with patch("iac_agent.cli.configured_workflow", return_value=Workflow()):
            with redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(0, run_cli([prompt]))
            pending = json.loads(stdout.getvalue())
            self.assertEqual("WAITING_FOR_INPUT", pending["status"])
            self.assertEqual(["region"], [question["topic"] for question in pending["questions"]])
            with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()) as stdout:
                directory = Path(tmp) / "generated"
                self.assertEqual(0, run_cli([prompt, "--answer", "region=Singapore", "--out", str(directory)]))
                result = json.loads(stdout.getvalue())
                self.assertEqual("SUCCEEDED", result["status"])
                self.assertEqual(str(directory), result["output_dir"])
                self.assertTrue((directory / "architecture.drawio").is_file())
                self.assertTrue((directory / "main.tf").is_file())


@contextmanager
def local_server():
    with tempfile.TemporaryDirectory() as temp, socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        service = RunService(RunStore(Path(temp) / "runs.sqlite"), Workflow())
        app = create_app(service, origin="http://localhost:5173", token="local-test-token")
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 5
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.01)
            if not server.started:
                raise RuntimeError("Uvicorn did not start")
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            if thread.is_alive():
                raise RuntimeError("Uvicorn did not shut down")


class APITests(unittest.TestCase):
    def test_http_validation_errors_and_cors(self):
        with local_server() as base:
            def request(path, *, method="GET", headers=None, data=None):
                req = urllib.request.Request(base + path, method=method, headers=headers or {}, data=data)
                try:
                    response = urllib.request.urlopen(req, timeout=5)
                except urllib.error.HTTPError as error:
                    response = error
                with response:
                    return response.status, response.headers, response.read()

            code, _, payload = request("/healthz")
            self.assertEqual((200, {"status": "ok"}), (code, json.loads(payload)))
            api = "/api/v1/runs"
            allowed = {"Origin": "http://localhost:5173"}
            code, headers, _ = request(api, method="OPTIONS", headers=allowed)
            self.assertEqual(204, code)
            self.assertEqual(allowed["Origin"], headers["Access-Control-Allow-Origin"])
            self.assertEqual("no-store", headers["Cache-Control"])
            self.assertEqual(403, request(api, headers={"Origin": "https://other.example"})[0])
            authorized = {"Authorization": "Bearer local-test-token", "Content-Type": "application/json"}
            cases = [
                ("GET", api + "/bad-id", None, 404, "ROUTE_NOT_FOUND"),
                ("GET", api, None, 405, "METHOD_NOT_ALLOWED"),
                ("POST", api, b"[1]", 400, "INVALID_JSON"),
                ("POST", api, b" " * 40_001, 400, "INVALID_JSON"),
            ]
            for method, path, data, expected_status, expected_error in cases:
                with self.subTest(method=method, path=path, expected_error=expected_error):
                    code, _, payload = request(path, method=method, headers=authorized, data=data)
                    self.assertEqual((expected_status, expected_error), (code, json.loads(payload)["error"]["code"]))

    @staticmethod
    def request(base, path, *, data=None, key=None, token=True):
        headers = {}
        if token:
            headers["Authorization"] = "Bearer local-test-token"
        if key:
            headers["Idempotency-Key"] = key
        if data is not None:
            data = json.dumps(data).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(base + path, data=data, headers=headers)
        try:
            response = urllib.request.urlopen(req, timeout=5)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            body = response.read()
            if response.headers.get_content_type() == "application/json":
                body = json.loads(body)
            return response.status, body

    def wait(self, base, path, statuses):
        for _ in range(150):
            code, snapshot = self.request(base, path)
            self.assertEqual(200, code)
            if snapshot["status"] in statuses:
                return snapshot
            time.sleep(0.025)
        self.fail(f"Run did not finish: {snapshot['status']}")

    def test_create_poll_resume_and_download(self):
        with local_server() as base:
            self.assertEqual(401, self.request(base, "/api/v1/runs", data={"text": "test"}, token=False)[0])
            request = {"text": "Tạo S3 private, cần lấy lại file bị ghi đè."}
            status, created = self.request(base, "/api/v1/runs", data=request, key="create-1")
            self.assertEqual(202, status)
            self.assertEqual((202, created), self.request(base, "/api/v1/runs", data=request, key="create-1"))
            self.assertEqual(409, self.request(base, "/api/v1/runs", data={"text": "new"}, key="create-1")[0])
            path = "/api/v1/runs/" + created["run_id"]
            waiting = self.wait(base, path, {"WAITING_FOR_INPUT", "FAILED"})
            self.assertEqual("WAITING_FOR_INPUT", waiting["status"])
            self.assertEqual(["user", "assistant"], [message["role"] for message in waiting["messages"]])
            self.assertEqual("region", waiting["messages"][-1]["question"]["id"])
            body = {"question_set_id": waiting["question_set"]["id"], "expected_run_version": waiting["run_version"],
                    "answers": [{"question_id": "region", "value": "Tokyo"}]}
            status, accepted = self.request(base, path + "/answers", data=body, key="answer-1")
            self.assertEqual(202, status)
            self.assertEqual((202, accepted), self.request(base, path + "/answers", data=body, key="answer-1"))
            self.assertEqual(409, self.request(base, path + "/answers", data=body, key="answer-2")[0])
            result = self.wait(base, path, {"SUCCEEDED", "FAILED"})
            self.assertEqual("SUCCEEDED", result["status"])
            self.assertEqual(["user", "assistant", "user", "assistant"], [message["role"] for message in result["messages"]])
            self.assertEqual("Tokyo", result["messages"][2]["text"])
            self.assertEqual("ap-northeast-1", result["messages"][3]["region"])
            code, archive = self.request(base, result["artifacts"]["terraform.zip"])
            self.assertEqual(200, code)
            with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
                self.assertIn("architecture.drawio", bundle.namelist())
                candidate = bundle.read("main.tf").decode()
                self.assertIn("aws_s3_bucket_versioning", load_hcl(candidate)["resource"])
                manifest = json.loads(bundle.read("manifest.json"))
                self.assertEqual(sha256(candidate), result["report"]["candidate_sha256"])
                self.assertEqual(sha256(candidate), manifest["artifacts"]["main.tf"]["sha256"])


if __name__ == "__main__":
    unittest.main()
