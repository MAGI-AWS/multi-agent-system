from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from iac_agent import __main__ as api_main
from iac_agent import cli


class EnvironmentTests(unittest.TestCase):
    def test_api_reads_provider_auth_and_database_from_dotenv(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".env").write_text(
                "IAC_LLM_PROVIDER=openai-compatible\n"
                "IAC_LLM_BASE_URL=https://models.example/v1\n"
                "IAC_MODEL_ID=file-model\n"
                "IAC_VALIDATION=catalog\n"
                "IAC_API_TOKEN=local-test-token\n"
                "IAC_DATABASE=from-dotenv.sqlite\n",
                encoding="utf-8",
            )
            with (
                patch.dict("os.environ", {}, clear=True),
                patch.object(api_main, "__file__", str(root / "iac_agent" / "__main__.py")),
                patch("sys.argv", ["iac_agent"]),
                patch.object(api_main, "RunStore") as store,
                patch.object(api_main, "RunService") as service,
                patch.object(api_main, "create_app") as create_app,
                patch.object(api_main.uvicorn, "run"),
                redirect_stdout(io.StringIO()),
            ):
                api_main.main()
                store.assert_called_once_with("from-dotenv.sqlite")
                self.assertEqual("file-model", service.call_args.args[1].model.model_id)
                self.assertEqual("local-test-token", create_app.call_args.kwargs["token"])

    def test_cli_preserves_exported_provider_over_dotenv(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".env").write_text(
                "IAC_LLM_PROVIDER=openai-compatible\nIAC_VALIDATION=catalog\n",
                encoding="utf-8",
            )
            with (
                patch.dict("os.environ", {"IAC_LLM_PROVIDER": "fixture"}, clear=True),
                patch.object(cli, "__file__", str(root / "iac_agent" / "cli.py")),
                redirect_stdout(io.StringIO()) as output,
            ):
                status = cli.main(["Tạo S3 private ở Singapore."])
            self.assertEqual(0, status)
            result = json.loads(output.getvalue())
            self.assertEqual("fixture", result["provider"])
            self.assertEqual("SUCCEEDED", result["status"])
