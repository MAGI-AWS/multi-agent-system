from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import stat
import tempfile
import unittest
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

from iac_agent.projects.domain import ProjectError, Replacement
from iac_agent.projects.__main__ import main as project_cli
from iac_agent.projects.importing import import_path, import_zip, normalize_files
from iac_agent.projects.indexing import inspect_project
from iac_agent.projects.repository import SQLiteProjectRepository
from iac_agent.projects.service import ProjectService
from test_system import local_server


SOURCES = {
    "network.tf": '# keep network\nresource "aws_vpc" "main" { cidr_block = "10.42.0.0/16" }\n',
    "compute.tf": '''# preserve this comment
resource "aws_instance" "app" {
  ami = var.ami
  instance_type = "t3.micro"
  subnet_id = aws_subnet.app.id
  tags = { literal = "aws_vpc.not_a_reference.id" }
}
resource "aws_subnet" "app" { vpc_id = aws_vpc.main.id }
variable "ami" { type = string }
''',
}


def archive(entries):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as bundle:
        for name, value in entries:
            bundle.writestr(name, value)
    return output.getvalue()


class ProjectImportTests(unittest.TestCase):
    def test_local_import_preserves_crlf_and_cli_exports_a_draft(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "project"
            source.mkdir()
            content = b'# preserve CRLF\r\nresource "aws_s3_bucket" "app" {}\r\n'
            (source / "main.tf").write_bytes(content)
            (source / ".terraform").mkdir()
            (source / ".terraform" / "generated.tf").write_text("not Terraform")
            self.assertEqual(content.decode(), import_path(source)["main.tf"])
            with redirect_stdout(io.StringIO()) as output:
                status = project_cli([str(source), "--db", str(root / "test.sqlite"), "--out", str(root / "export")])
            self.assertEqual(0, status)
            self.assertEqual("NOT_RUN", json.loads(output.getvalue())["validation_status"])
            with zipfile.ZipFile(root / "export" / "draft.zip") as bundle:
                self.assertEqual(content, bundle.read("main.tf"))

    def test_zip_filters_generated_files_without_extracting(self):
        files, ignored = import_zip(archive([
            ("project/main.tf", SOURCES["network.tf"]),
            ("project/.terraform/providers/x", "binary"),
            ("project/terraform.tfstate", "secret-state"),
            ("project/.env", "secret"),
        ]))
        self.assertEqual({"project/main.tf": SOURCES["network.tf"]}, files)
        self.assertEqual(3, len(ignored))
        self.assertEqual("root", inspect_project(files).nodes[0].scope)
        self.assertEqual("project", inspect_project(files).root_directory)

    def test_rejects_unsafe_and_duplicate_archive_paths(self):
        for name in ("../outside.tf", "/absolute.tf", "C:/drive.tf", "a\\b.tf", "../ignored.txt"):
            with self.subTest(name=name), self.assertRaises(ProjectError):
                import_zip(archive([(name, "")] ))
        info = zipfile.ZipInfo("symlink.tf")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        with self.assertRaises(ProjectError):
            import_zip(archive([(info, "target.tf")]))

    def test_rejects_binary_and_non_source_input(self):
        for files in ({"main.tf": "\0"}, {"../main.tf": ""}, {".env": ""}, {}):
            with self.subTest(files=files), self.assertRaises(ProjectError):
                normalize_files(files)
        with self.assertRaises(ProjectError):
            import_zip(b"not-a-zip")


class ProjectIndexTests(unittest.TestCase):
    def test_cross_file_references_and_source_ranges(self):
        inspection = inspect_project(SOURCES)
        self.assertTrue(inspection.parsed)
        nodes = {node.id: node for node in inspection.nodes}
        self.assertEqual("compute.tf", nodes["aws_instance.app"].file)
        self.assertEqual(2, nodes["aws_instance.app"].line)
        self.assertEqual({("aws_instance.app", "var.ami"), ("aws_instance.app", "aws_subnet.app"),
                          ("aws_subnet.app", "aws_vpc.main")},
                         {(edge.source, edge.target) for edge in inspection.edges})
        self.assertFalse(any("not_a_reference" in diagnostic.message for diagnostic in inspection.diagnostics))

    def test_modules_and_instances_remain_symbolic_and_scoped(self):
        files = {
            "main.tf": 'module "network" { source = "./modules/network" }\nresource "aws_vpc" "main" { count = 2 cidr_block = "10.0.0.0/16" }',
            "modules/network/main.tf": 'resource "aws_vpc" "main" { cidr_block = "10.1.0.0/16" }',
        }
        inspection = inspect_project(files)
        self.assertTrue(inspection.parsed)
        self.assertEqual({"module.network", "aws_vpc.main", "modules/network::aws_vpc.main"},
                         {node.id for node in inspection.nodes})
        self.assertTrue(all(node.symbolic for node in inspection.nodes))
        self.assertIn("MODULE_SYMBOLIC", [item.code for item in inspection.diagnostics])

    def test_locals_depend_on_and_escaped_interpolation(self):
        source = '''
variable "name" { type = string }
locals { a = var.name b = "${local.a}" }
resource "aws_s3_bucket" "a" { bucket = "$${var.not_a_reference}" }
resource "aws_s3_bucket" "b" { depends_on = [aws_s3_bucket.a] bucket = local.b }
'''
        inspection = inspect_project({"main.tf": source})
        self.assertTrue(inspection.parsed)
        self.assertIn(("aws_s3_bucket.b", "aws_s3_bucket.a", "depends_on"),
                      {(edge.source, edge.target, edge.kind) for edge in inspection.edges})
        self.assertFalse(any(edge.source == "aws_s3_bucket.a" for edge in inspection.edges))
        self.assertEqual({"var.name"}, {edge.target for edge in inspection.edges if edge.source == "local.a"})
        self.assertEqual({"local.a"}, {edge.target for edge in inspection.edges if edge.source == "local.b"})

    def test_json_sources_and_duplicate_declarations(self):
        files = {"network.tf.json": json.dumps({"resource": {"aws_vpc": {"main": {"cidr_block": "10.0.0.0/16"}}}}),
                 "subnet.tf.json": json.dumps({"resource": {"aws_subnet": {"app": {"vpc_id": "${aws_vpc.main.id}"}}}})}
        inspection = inspect_project(files)
        self.assertTrue(inspection.parsed)
        self.assertEqual("aws_vpc.main", inspection.edges[0].target)
        files["duplicate.tf"] = 'resource "aws_vpc" "main" { cidr_block = "10.1.0.0/16" }'
        self.assertFalse(inspect_project(files).parsed)

    def test_invalid_hcl_is_a_draft_diagnostic_not_a_validation_pass(self):
        inspection = inspect_project({"main.tf": 'resource "aws_vpc" "main" {'}).to_dict()
        self.assertEqual("PARTIAL", inspection["evidence_level"])
        self.assertEqual("NOT_RUN", inspection["validation_status"])
        self.assertEqual("SOURCE_PARSE_ERROR", inspection["diagnostics"][0]["code"])

    def test_json_labels_cannot_create_invalid_xml_identifiers(self):
        files = {"main.tf.json": json.dumps({"resource": {"aws_s3_bucket": {"bad\u0001label": {}}}})}
        inspection = inspect_project(files)
        self.assertFalse(inspection.parsed)
        self.assertEqual((), inspection.nodes)


class ProjectRevisionTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "projects.sqlite"
        self.repository = SQLiteProjectRepository(self.path)
        self.service = ProjectService(self.repository)

    def test_revision_preserves_unrelated_source_and_survives_restart(self):
        project = self.service.create("Existing project", SOURCES)
        identifier = project["project_id"]
        edit = Replacement("compute.tf", 'instance_type = "t3.micro"', 'instance_type = "t3.small"')
        updated = self.service.revise(identifier, 1, [edit])
        self.assertEqual(SOURCES["network.tf"], updated["revision"]["files"]["network.tf"])
        self.assertEqual(SOURCES["compute.tf"].replace('"t3.micro"', '"t3.small"'), updated["revision"]["files"]["compute.tf"])
        self.assertEqual(["aws_instance.app"], updated["revision"]["topology_diff"]["changed"])
        restarted = ProjectService(SQLiteProjectRepository(self.path))
        self.assertEqual(updated, restarted.get(identifier))
        self.assertEqual(SOURCES, restarted.get(identifier, 1)["revision"]["files"])
        self.assertEqual(2, len(restarted.history(identifier)))

    def test_idempotency_replays_original_result_and_rejects_conflicts(self):
        project = self.service.create("Existing", SOURCES, key="create-1")
        self.assertEqual(project, self.service.create("Existing", SOURCES, key="create-1"))
        with self.assertRaises(ProjectError) as raised:
            self.service.create("Other", SOURCES, key="create-1")
        self.assertEqual("IDEMPOTENCY_CONFLICT", raised.exception.code)
        edits = [Replacement("compute.tf", '"t3.micro"', '"t3.small"')]
        updated = self.service.revise(project["project_id"], 1, edits, key="edit-1")
        self.assertEqual(updated, self.service.revise(project["project_id"], 1, edits, key="edit-1"))

    def test_conflicting_and_overlapping_edits_are_rejected(self):
        project = self.service.create("Existing", SOURCES)
        with self.assertRaises(ProjectError) as raised:
            self.service.revise(project["project_id"], 1, [Replacement("compute.tf", "resource", "module")])
        self.assertEqual("AMBIGUOUS_EDIT", raised.exception.code)
        with self.assertRaises(ProjectError) as raised:
            self.service.revise(project["project_id"], 1, [Replacement("compute.tf", '"t3.micro"', '"t3.small"'),
                                                          Replacement("compute.tf", "t3.micro", "t3.medium")])
        self.assertEqual("OVERLAPPING_EDITS", raised.exception.code)

    def test_concurrent_writes_only_append_one_revision(self):
        project = self.service.create("Existing", SOURCES)
        def change(value):
            try:
                self.service.revise(project["project_id"], 1, [Replacement("compute.tf", '"t3.micro"', f'"{value}"')])
                return "saved"
            except ProjectError as error:
                return error.code
        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(change, ("t3.small", "t3.medium")))
        self.assertCountEqual(["saved", "STALE_REVISION"], outcomes)
        self.assertEqual(2, len(self.service.history(project["project_id"])))

    def test_ownership_and_unverified_export(self):
        project = self.service.create("Existing", SOURCES)
        with self.assertRaises(ProjectError) as raised:
            ProjectService(self.repository, owner="someone-else").get(project["project_id"])
        self.assertEqual(404, raised.exception.status)
        payload, media_type = self.service.export(project["project_id"], 1, "draft.zip")
        self.assertEqual("application/zip", media_type)
        with zipfile.ZipFile(io.BytesIO(payload)) as bundle:
            self.assertEqual(SOURCES["network.tf"], bundle.read("network.tf").decode())
            self.assertEqual("NOT_RUN", json.loads(bundle.read("__magi__/manifest.json"))["validation_status"])
            ET.fromstring(bundle.read("__magi__/architecture.drawio"))


class ProjectAPITests(unittest.TestCase):
    @staticmethod
    def request(base, path, data=None, *, content_type="application/json", token=True):
        headers = {"Authorization": "Bearer local-test-token"} if token else {}
        if isinstance(data, dict):
            data = json.dumps(data).encode()
        if data is not None:
            headers["Content-Type"] = content_type
        request = urllib.request.Request(base + path, data=data, headers=headers)
        try:
            response = urllib.request.urlopen(request, timeout=5)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            payload = response.read()
            return response.status, json.loads(payload) if response.headers.get_content_type() == "application/json" else payload

    def test_import_revision_and_export_over_http(self):
        with local_server() as base:
            status, project = self.request(base, "/api/v1/projects", {"name": "Imported", "files": SOURCES})
            self.assertEqual(201, status)
            path = f"/api/v1/projects/{project['project_id']}"
            status, changed = self.request(base, path + "/revisions", {"expected_revision": 1, "edits": [
                {"file": "compute.tf", "before": '"t3.micro"', "after": '"t3.small"'},
            ]})
            self.assertEqual((201, 2), (status, changed["revision"]["number"]))
            self.assertEqual(401, self.request(base, path, token=False)[0])
            self.assertEqual(200, self.request(base, path + "/revisions/1/artifacts/architecture.drawio")[0])
            status, zipped = self.request(base, path + "/revisions/2/artifacts/draft.zip")
            self.assertEqual(200, status)
            self.assertTrue(zipfile.is_zipfile(io.BytesIO(zipped)))

    def test_zip_and_swagger_schema(self):
        with local_server() as base:
            status, project = self.request(base, "/api/v1/projects/import-zip?name=Archive",
                                           archive(list(SOURCES.items())), content_type="application/zip")
            self.assertEqual(201, status)
            self.assertEqual(1, project["revision"]["number"])
            status, schema = self.request(base, "/openapi.json", token=False)
            self.assertEqual(200, status)
            body = schema["paths"]["/api/v1/projects/{project_id}/revisions"]["post"]["requestBody"]
            self.assertIn("edits", body["content"]["application/json"]["schema"]["properties"])
