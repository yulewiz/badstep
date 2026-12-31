"""Read Claude Code and Codex session logs as TrajectDB spans."""

import re
from typing import Iterator

from .model import parsed, text_of

_CONTEXT = re.compile(r"<(environment_context|system-reminder|permissions instructions|turn_aborted)\b[^>]*>.*?</\1>", re.S)
_RAN = re.compile(r"Script (completed|failed)\nWall time:? [\d.]+ seconds\nOutput:?\n*")
_EXIT = re.compile(r"^(?:Exit code:?\s*|Process exited with code )(-?\d+)\b", re.I)


def _text(content) -> str:
    if isinstance(content, list):
        return "\n".join(b["text"] for b in content if isinstance(b, dict)
                         and b.get("type") in ("text", "input_text", "output_text") and isinstance(b.get("text"), str))
    return text_of(content)


def _claude(row: dict) -> Iterator[dict]:
    role, message = row.get("type"), row.get("message")
    if role not in ("user", "assistant", "system", "developer") or not isinstance(message, dict):
        return
    content = message.get("content")
    if isinstance(content, str) or role != "assistant":
        yield {"role": role, "content": content}
    if not isinstance(content, list):
        return
    for block in content:
        if not isinstance(block, dict):
            continue
        if role == "assistant" and block.get("type") == "text":
            yield {"role": role, "content": block.get("text")}
        elif role == "assistant" and block.get("type") == "tool_use":
            yield {"call": block.get("id"), "tool_name": block.get("name"), "tool_args": block.get("input")}
        elif role == "user" and block.get("type") == "tool_result":
            yield {"reply": block.get("tool_use_id"), "result": block.get("content"), "error": block.get("is_error")}


def _codex(row: dict) -> Iterator[dict]:
    item = row.get("payload")
    if not isinstance(item, dict):
        return
    if row.get("type") == "session_meta":
        base = item.get("base_instructions")
        if base:
            yield {"role": "system", "content": base.get("text") if isinstance(base, dict) else base}
    if row.get("type") != "response_item":
        return
    kind = item.get("type")
    if kind == "message":
        yield {"role": item.get("role"), "content": item.get("content")}
    elif kind in ("function_call", "custom_tool_call"):
        args = item.get("arguments") if kind == "function_call" else item.get("input")
        yield {"call": item.get("call_id"), "tool_name": item.get("name"), "tool_args": args}
    elif kind in ("function_call_output", "custom_tool_call_output"):
        yield {"reply": item.get("call_id"), "result": item.get("output"), "error": item.get("is_error"),
               "exit_code": item.get("exit_code")}


def _finish(span: dict, event: dict) -> None:
    result = event["result"]
    doc = parsed(result)
    code = event.get("exit_code")
    if isinstance(doc, dict):
        meta = doc.get("metadata")
        if isinstance(meta, dict):
            code = meta.get("exit_code", code)
        code = doc.get("exit_code", code)
        if "output" in doc and ("metadata" in doc or "exit_code" in doc):
            result = doc["output"]
    body = _text(result)
    ran = _RAN.match(body)
    if ran:
        body = body[ran.end():]
        code = 1 if ran.group(1) == "failed" else code
    match = _EXIT.match(body.strip())
    if code is None and match:
        code = match.group(1)
    failed = event.get("error") or code not in (None, 0, "0")
    span.update(tool_result=body, status="ERROR" if failed else "OK")


def session_spans(text: str) -> list | None:
    """None leaves the document to the regular span reader."""
    if '"sessionId"' not in text and '"session_meta"' not in text:
        return None
    rows = [r for line in text.splitlines() if isinstance(r := parsed(line), dict)]
    if any(("span_id" in r or "spanId" in r) and ("trace_id" in r or "traceId" in r) for r in rows):
        return None
    main = [r for r in rows if not r.get("isSidechain")]
    alone = not any(r.get("type") in ("user", "assistant") for r in main)      # the file of a helper agent holds nothing but its own side of the story
    if alone:
        main = rows
    for row in main:
        meta = row.get("payload")
        if row.get("type") == "session_meta" and isinstance(meta, dict):
            session = meta.get("session_id") or meta.get("id")
            if session:
                events = _codex
                break
        if row.get("sessionId") and row.get("type") in ("user", "assistant") and isinstance(row.get("message"), dict):
            session, events = alone and row.get("agentId") or row["sessionId"], _claude
            break
    else:
        return None

    spans, pending, calls = [], [], {}

    def add(kind: str, timestamp, **fields) -> dict:
        index = len(spans) + 1
        span = dict(trace_id=session, span_id=str(index), step_index=index, timestamp=timestamp,
                    agent_name="Codex" if events is _codex else "Claude Code",
                    kind=kind, input_messages=pending[:], **fields)
        pending.clear()
        spans.append(span)
        return span

    for row in main:
        for event in events(row):
            if "reply" in event:
                span = calls.pop(event["reply"], None)
                if span:
                    _finish(span, event)
            elif "call" in event:
                key = event.pop("call")
                span = add("TOOL", row.get("timestamp"), **event)
                if key:
                    calls[key] = span
            else:
                role, body = event["role"], _text(event["content"])
                if role == "user":
                    body = _CONTEXT.sub("", body).strip()
                    if body.startswith("# AGENTS.md instructions") and "<INSTRUCTIONS>" in body:
                        role = "system"
                if not body.strip():
                    continue
                if role == "assistant":
                    add("LLM", row.get("timestamp"), name="message", output_text=body)
                elif role in ("user", "system", "developer"):
                    if role == "user" and not spans and any(m["role"] == "user" for m in pending):
                        add("INPUT", None)
                    pending.append({"role": "system" if role == "developer" else role, "content": body})
    if pending:
        add("INPUT", None)
    return spans
