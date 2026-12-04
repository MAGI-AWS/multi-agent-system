"""Run Terraform's static checks against a local provider mirror."""

import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

from .terraform import FILE_NAME
from .budget import limited, timeout as budget_timeout


INIT_CHECK = "terraform.init"
VALIDATE_CHECK = "terraform.validate"
INIT_ARGS = ("init", "-backend=false", "-input=false", "-lockfile=readonly", "-no-color")
VALIDATE_ARGS = ("validate", "-json")


class TerraformCLI:
    def __init__(self, executable: str, mirror: Path, lockfile: Path):
        self.executable = executable
        self.mirror = mirror.resolve(strict=True)
        self.lock = lockfile.read_text(encoding="utf-8")
        if not self.mirror.is_dir() or not self.lock:
            raise ValueError("Dùng provider mirror hợp lệ và lockfile khác rỗng.")

    @classmethod
    def configured(cls):
        path = shutil.which(os.getenv("IAC_TERRAFORM_BIN", "terraform"))
        mirror = os.getenv("IAC_PROVIDER_MIRROR")
        lockfile = os.getenv("IAC_PROVIDER_LOCKFILE")
        if not path or not mirror or not lockfile:
            return None
        return cls(str(Path(path).resolve()), Path(mirror), Path(lockfile))

    def check(self, candidate: str) -> list[dict]:
        with TemporaryDirectory(prefix="iac-terraform-") as temp:
            root = Path(temp)
            (root / FILE_NAME).write_text(candidate, encoding="utf-8")
            (root / ".terraform.lock.hcl").write_text(self.lock, encoding="utf-8")
            config = root / "terraform.rc"
            config.write_text(
                "disable_checkpoint = true\nprovider_installation {\n  filesystem_mirror {\n"
                f"    path = {json.dumps(str(self.mirror))}\n"
                '    include = ["registry.terraform.io/hashicorp/aws"]\n  }\n}\n',
                encoding="utf-8",
            )
            env = {
                "PATH": os.defpath,
                "HOME": temp,
                "TF_CLI_CONFIG_FILE": str(config),
                "TF_IN_AUTOMATION": "1",
                "AWS_EC2_METADATA_DISABLED": "true",
            }
            init = self._run_check(INIT_CHECK, INIT_ARGS, root, env)
            if init["status"] != "PASS":
                return [init, {"id": VALIDATE_CHECK, "required": True, "status": "SKIPPED"}]
            return [init, self._run_check(VALIDATE_CHECK, VALIDATE_ARGS, root, env)]

    @limited('tool')
    def _run_check(self, name, args, root, env):
        try:
            completed = subprocess.run(
                [self.executable, *args], cwd=root, env=env,
                capture_output=True, text=True, timeout=budget_timeout(45), check=False,
            )
            passed = completed.returncode == 0
            evidence = {"exit_code": completed.returncode}
            if name == VALIDATE_CHECK:
                decoded = json.loads(completed.stdout)
                if not isinstance(decoded, dict) or type(decoded.get("valid")) is not bool:
                    raise ValueError("Invalid Terraform diagnostics")
                passed = passed and decoded["valid"]
                evidence["diagnostics"] = [
                    {key: diagnostic[key][:300] for key in ("severity", "summary", "address")
                     if isinstance(diagnostic.get(key), str)}
                    for diagnostic in decoded.get("diagnostics", [])[:8]
                ]
            return {"id": name, "required": True, "status": "PASS" if passed else "FAIL", "evidence": evidence}
        except (OSError, TypeError, ValueError, subprocess.TimeoutExpired):
            return {
                "id": name, "required": True, "status": "UNKNOWN",
                "evidence": {"reason": "Tool unavailable, timed out or returned invalid output"},
            }


def terraform_checks(candidate: str, cli: TerraformCLI | None, required: bool) -> list[dict]:
    if required and cli:
        return cli.check(candidate)
    if required:
        status, reason = "UNKNOWN", "Terraform binary, explicit provider mirror and lockfile required"
    else:
        status, reason = "SKIPPED", "Outside the catalog verification profile"
    return [{"id": name, "required": required, "status": status, "evidence": {"reason": reason}}
            for name in (INIT_CHECK, VALIDATE_CHECK)]
