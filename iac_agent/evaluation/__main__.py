"""Run an internal suite; fixture is the default, --live explicitly enables model calls."""

import argparse
import json
from pathlib import Path

from dotenv import load_dotenv

from ..workflow import Workflow, configured_workflow
from .runner import evaluate, load_cases


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", required=True, type=Path)
    parser.add_argument("--out", type=Path, help="Write a NEW report file")
    parser.add_argument("--live", action="store_true", help="Use configured provider; may incur API charges")
    args = parser.parse_args(argv)
    try:
        if args.live:
            load_dotenv(Path(__file__).resolve().parents[2] / ".env", override=False)
        workflow = configured_workflow() if args.live else Workflow()
        report = evaluate(load_cases(args.cases), workflow)
        output = json.dumps(report, ensure_ascii=False, indent=2)
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            with args.out.open("x", encoding="utf-8") as stream:
                stream.write(output + "\n")
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(output)
    return int(report["behavior_passed"] != report["total"])


if __name__ == "__main__":
    raise SystemExit(main())
