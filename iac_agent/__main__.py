"""Run the FastAPI service with python -m iac_agent."""

import argparse
import os

import uvicorn

from .api import create_app
from .service import RunService, RunStore
from .telemetry import configured_telemetry
from .workflow import configured_workflow


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--db", default=os.getenv("IAC_DATABASE", ".iac-agent/runs.sqlite"))
    args = parser.parse_args()
    try:
        workflow = configured_workflow()
        service = RunService(RunStore(args.db), workflow, telemetry=configured_telemetry())
    except (OSError, ValueError) as error:
        parser.error(str(error))
    app = create_app(service, origin=os.getenv("IAC_ALLOWED_ORIGIN"), token=os.getenv("IAC_API_TOKEN"))
    print(f"IaC API | provider={workflow.provider} | profile={workflow.validation}", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=args.port, workers=1, access_log=False)


if __name__ == "__main__":
    main()
