"""Build chat turns from the real questions and results of a run."""


def assistant_turn(run: dict) -> dict | None:
    status = run["status"]
    if status == 'SUCCEEDED' and run.get('assistant_message'):
        return {'role': 'assistant', 'kind': 'text', 'text': run['assistant_message']}
    if status == "WAITING_FOR_INPUT":
        questions = run.get("question_set", {}).get("questions", [])
        if questions:
            return {"role": "assistant", "kind": "question", "question": questions[0]}
    if status == "FAILED":
        return {"role": "assistant", "kind": "error", "error": run.get("error", {})}
    if status == "SUCCEEDED":
        checks = {check["id"]: check for check in run.get("report", {}).get("checks", [])}
        required = [check for check in checks.values() if check["required"]]
        selected = checks.get("catalog.workloads", {}).get("expected", [])
        return {
            "role": "assistant",
            "kind": "result",
            "region": checks.get("aws.region", {}).get("expected"),
            "workloads": [name for name, present in zip(("vpc", "ec2", "s3"), selected) if present],
            "passed": sum(check["status"] == "PASS" for check in required),
            "required": len(required),
        }
    return None


def conversation(run: dict) -> list[dict]:
    if "messages" in run:
        return run["messages"]
    messages = [{"role": "user", "text": run["text"]}]
    messages.extend({"role": "user", "text": answer["value"]} for answer in run.get("answers", []))
    reply = assistant_turn(run)
    if reply is not None:
        messages.append(reply)
    return messages
