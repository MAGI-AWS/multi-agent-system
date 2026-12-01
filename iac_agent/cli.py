"""Run one agent pipeline directly, with JSON on stdout."""

import argparse
import json
from pathlib import Path

from dotenv import load_dotenv

from .catalog import CHECKLIST
from .providers import AgentError
from .service import MAX_ANSWERS, MAX_REQUEST_LENGTH
from .workflow import configured_workflow
from .websites.intake import TOPICS as WEBSITE_TOPICS


def answer_arg(text: str) -> dict:
    topic, _, value = text.partition("=")
    if topic not in CHECKLIST.keys() | WEBSITE_TOPICS or not 1 <= len(value.strip()) <= 1000 or "\0" in value:
        raise argparse.ArgumentTypeError("Dùng --answer topic=giá_trị với topic từ câu hỏi, ví dụ region=Singapore.")
    return {"question_id": topic, "value": value.strip()}


def main(argv=None) -> int:
    load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("text", help="Yêu cầu hạ tầng bằng tiếng Việt hoặc tiếng Anh.")
    parser.add_argument("--answer", action="append", type=answer_arg, default=[], metavar="TOPIC=VALUE")
    parser.add_argument("--out", type=Path, metavar="DIR", help="Xuất file vào thư mục mới khi run thành công.")
    args = parser.parse_args(argv)
    text = args.text.strip()
    if not 1 <= len(text) <= MAX_REQUEST_LENGTH or "\0" in text:
        parser.error(f"Yêu cầu phải có từ 1 đến {MAX_REQUEST_LENGTH} ký tự.")
    if len(args.answer) > MAX_ANSWERS:
        parser.error(f"Chỉ nhận tối đa {MAX_ANSWERS} câu trả lời.")
    if args.out is not None and (args.out.exists() or args.out.is_symlink()):
        parser.error(f"Thư mục đầu ra đã tồn tại: {args.out}")

    stages = []
    try:
        workflow = configured_workflow()
    except (OSError, ValueError) as error:
        parser.error(str(error))
    try:
        result = workflow.run(text, args.answer, lambda stage, _details=None: stages.append(stage))
    except AgentError as error:
        result = {"status": "FAILED", "error": {"code": error.code, "message": str(error),
                                               "retryable": error.retryable}}
    files = result.pop("files", {})
    if files:
        result["artifact_names"] = sorted(files)
        if args.out is not None:
            try:
                args.out.mkdir(parents=True, exist_ok=False)
                for name, content in files.items():
                    (args.out / name).write_text(content, encoding="utf-8")
            except OSError as error:
                parser.error(f"Không ghi được artifact vào {args.out}: {error.strerror}")
            result["output_dir"] = str(args.out.resolve())
    print(json.dumps({"provider": workflow.provider, "profile": workflow.validation, "stages": stages, **result},
                     ensure_ascii=False, indent=2))
    return int(result["status"] == "FAILED")


if __name__ == "__main__":
    raise SystemExit(main())
