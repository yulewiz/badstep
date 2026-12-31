"""One shape for a recorded run, whatever recorder it came from."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import cached_property
from typing import Any, Iterable, Iterator

ACTING = {"TOOL", "MCP", "RETRIEVER"}
SPEAKING = {"LLM", "AGENT", "CHAIN", "HANDOFF"}


def text_of(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


def parsed(value: Any) -> Any:
    """The JSON inside a string, or None when it is plain prose."""
    if isinstance(value, (dict, list)):
        return value
    if not isinstance(value, str):
        return None
    s = value.strip()
    if not s or s[0] not in "{[":
        return None
    try:
        return json.loads(s)
    except ValueError:
        return None


_LINE = re.compile(r"^[\s>*|-]*([A-Za-z][\w /()-]{0,38}?)[*`]*\s*[:=]\s*(?!//)(\S.*?)[\s|;,]*$")
_PAIR = re.compile(r"\b([A-Za-z_][\w.-]*)=(\"[^\"]*\"|'[^']*'|[^\s,;&)]+)")
_FENCE = re.compile(r"```(?:json)?\s*([\[{].*?[\]}])\s*```", re.S)


def plain(value: str) -> Any:
    v = value.strip().strip("\"'`*")
    low = v.lower()
    if low in {"true", "false"}:
        return low == "true"
    if re.fullmatch(r"-?\d+", v) and len(v) < 16 and not (len(v) > 1 and v[0] == "0"):
        return int(v)
    if re.fullmatch(r"-?\d+\.\d+", v):
        return float(v)
    return v


def _table(lines: list) -> list | None:
    lines = [ln for ln in lines if not re.fullmatch(r"[\s|:+-]+", ln)]      # the ruler under a heading
    for cut in ("|", "\t", ","):
        rows = [[c.strip() for c in ln.strip().strip("|").split(cut)] for ln in lines if ln.count(cut) >= 1]
        if len(rows) >= 2 and len(rows) >= .7 * len(lines) and len(rows[0]) >= 2 and len({len(r) for r in rows}) == 1 \
                and all(re.fullmatch(r"[A-Za-z_][\w /%$().-]*", c) for c in rows[0]):
            return [dict(zip(rows[0], map(plain, r))) for r in rows[1:]]
    return None


_NUMBERED = re.compile(r"^\s*\d+[\t:|-]")
_SOURCE = re.compile(r"""^\s*(?:(?:async\s+)?def\s+\w+\s*\(|class\s+\w+.*[:{]\s*$|(?:from\s+[\w.]+\s+)?import\s+[\w.{*"']|(?:export\s+)?(?:const|let|var|function)\s+[\w{\[]|"""
                     r"""(?:public|private|protected|static|func|fn|pub)\s+\w|(?:if|for|while|switch|elif|else|try|catch|except|with)\b.*[:{]\s*$|return\b|#include\b|"""
                     r"""@@ .* @@|diff --git |[+-]{3} \S|</?[A-Za-z][\w-]*[^>]*>)|[;{}]\s*$|\)\s*[;:{]\s*$|^\s*[\w.\[\]]+\s*[+-]?=\s*[\w.]+\(""")


def is_code(text: str) -> bool:
    """Source someone wrote, or a listing of it. What stands in it is not a fact about the run."""
    lines = [ln for ln in text[:20000].splitlines() if ln.strip()][:400]
    if len(lines) < 3:
        return False
    listed = sum(bool(_NUMBERED.match(ln)) for ln in lines) > .6 * len(lines)
    hits = sum(bool(_SOURCE.search(_NUMBERED.sub("", ln, count=1) if listed else ln)) for ln in lines)
    return hits >= 3 and hits > .25 * len(lines)


def data_of(value: Any) -> Any:
    """Structure from JSON, a table, or key: value lines. None for prose and for source code."""
    doc = parsed(value)
    if doc is not None:
        if isinstance(doc, dict) and len(doc) == 1:
            inner = parsed(next(iter(doc.values())))
            return inner if inner is not None and isinstance(next(iter(doc.values())), str) else doc
        return doc
    if not isinstance(value, str) or not value.strip():
        return None
    fenced = _FENCE.search(value)
    if fenced and parsed(fenced.group(1)) is not None:
        return parsed(fenced.group(1))
    if is_code(value):
        return None
    lines = [ln for ln in value.splitlines() if ln.strip()][:5000]
    table = _table(lines)
    if table:
        return table
    found: dict = {}
    for ln in lines:
        pairs = _PAIR.findall(ln)
        m = _LINE.match(ln)
        if len(pairs) >= 2 or pairs and not m:
            for k, v in pairs:
                found.setdefault(k, plain(v))
        elif m and len(m.group(2)) < 160:
            found.setdefault(m.group(1).strip(), plain(m.group(2)))
    return found or None


@dataclass
class Step:
    index: int
    span_id: str
    kind: str
    name: str = ""
    agent: str = ""
    tool: str = ""
    status: str = "UNSET"
    status_message: str = ""
    messages: list = field(default_factory=list)
    output: str = ""
    args: str = ""
    result: str = ""
    parent: str | None = None
    start_ns: int = 0
    attributes: dict = field(default_factory=dict)

    @property
    def acts(self) -> bool:
        return self.kind in ACTING or bool(self.tool and self.kind not in SPEAKING)

    @cached_property
    def speech(self) -> str:
        """What was said. A message that only carries a tool call is an intent, not a statement."""
        doc = parsed(self.output) if self.output.lstrip()[:1] in ("{", "[") else None
        parts = doc if isinstance(doc, list) else [doc]
        calls = [p for p in parts if isinstance(p, dict) and (p.get("tool_calls") or p.get("function_call") or p.get("type") in {"tool_use", "tool_call", "function_call"})]
        if not calls:
            return self.output
        return "\n".join(text_of(p.get("content") or p.get("text") or "") for p in parts if isinstance(p, dict) and p.get("type") not in {"tool_use", "tool_call", "function_call"})

    @property
    def label(self) -> str:
        return self.tool or self.name or self.kind.lower()


@dataclass
class Run:
    trace_id: str
    steps: list
    root: Step | None = None

    @property
    def request(self) -> str:
        return "\n".join(self._by_role("user"))

    @property
    def rules(self) -> str:
        return "\n".join(self._by_role("system"))

    def _by_role(self, role: str) -> list:
        return [body for _, r, body in self.heard if r == role]

    @cached_property
    def heard(self) -> list:
        """(step, role, text) of each message once, where it first appeared.

        Agents pass notes to each other as "user" messages. Text an earlier step produced is not the user speaking."""
        out, seen, made = [], set(), set()
        for step in ([self.root] if self.root else []) + self.steps:
            for m in step.messages:
                body = text_of(m.get("content"))
                if body and body not in seen:
                    seen.add(body)
                    own = " ".join(body.split()).lower() in made
                    out.append((step, "agent" if own and m.get("role") in {"user", "system"} else m.get("role"), body))
            if step is not self.root:
                made.update(" ".join(t.split()).lower() for t in (step.output, step.args, step.result) if t)
        return out

    def opening(self, role: str) -> str:
        """What was on the table before the first step ran."""
        first = self.root or (self.steps[0] if self.steps else None)
        early = [b for s, r, b in self.heard if r == role and (s is first or s in self.steps[:1])]
        return "\n".join(early or [b for _, r, b in self.heard if r == role][:1])

    @property
    def last_word(self) -> Step | None:
        for step in reversed(self.steps):
            if not step.acts and step.speech.strip():
                return step
        return None


def _first(row: dict, *names: str, default: Any = "") -> Any:
    for n in names:
        v = row.get(n)
        if v not in (None, ""):
            return v
    return default


def _messages(value: Any) -> list:
    value = parsed(value) if isinstance(value, str) else value
    if isinstance(value, dict):
        value = value.get("messages", [value])
    return [m for m in value or [] if isinstance(m, dict)]


# --- recorders do not agree on names ----------------------------------------

STATES = {"2": "ERROR", "STATUS_CODE_ERROR": "ERROR", "FAILED": "ERROR", "FAILURE": "ERROR", "1": "OK", "STATUS_CODE_OK": "OK", "SUCCESS": "OK",
          "0": "UNSET", "": "UNSET", "STATUS_CODE_UNSET": "UNSET"}
KIND_NAMES = {"CHAT": "LLM", "TEXT_COMPLETION": "LLM", "GENERATE_CONTENT": "LLM", "GENERATION": "LLM", "EXECUTE_TOOL": "TOOL", "TOOL_CALL": "TOOL",
              "FUNCTION": "TOOL", "INVOKE_AGENT": "AGENT", "WORKFLOW": "CHAIN", "RETRIEVAL": "RETRIEVER"}
WRAPPERS = ("resource_spans", "scope_spans", "spans", "steps", "traces", "runs", "rows", "data")
CLOCKS = ("start_time_unix_nano", "start_time", "started_at", "timestamp")


def snake(key: str) -> str:
    return re.sub(r"(?<=[a-z0-9])([A-Z])", r"_\1", key).lower()


def nanos(value: Any) -> int:
    """Nanoseconds from ISO text or a count of seconds, milli-, micro- or nanoseconds."""
    try:
        n = float(value)
    except (TypeError, ValueError):
        text = re.sub(r"\.(\d+)", lambda m: "." + (m.group(1) + "000000")[:6], str(value or "").strip().replace("Z", "+00:00"))
        try:
            when = datetime.fromisoformat(text)
        except ValueError:
            return 0
        n = (when if when.tzinfo else when.replace(tzinfo=timezone.utc)).timestamp()
    for size, unit in ((1e11, 10**9), (1e14, 10**6), (1e17, 10**3)):
        if n < size:
            return round(n * unit)
    return int(value)


def bare(value: Any) -> Any:
    """OTLP wraps each value in its type: {"stringValue": "x"}."""
    if isinstance(value, dict) and len(value) == 1:
        (kind, inner), = value.items()
        if kind == "intValue":
            return int(inner)
        if kind == "arrayValue":
            return [bare(v) for v in (inner or {}).get("values", [])]
        if kind == "kvlistValue":
            return facts_of((inner or {}).get("values"))
        if kind in {"stringValue", "boolValue", "doubleValue", "bytesValue"}:
            return inner
    return value


def facts_of(value: Any) -> dict:
    value = parsed(value) if isinstance(value, str) else value
    if isinstance(value, list):
        return {str(a["key"]): bare(a.get("value")) for a in value if isinstance(a, dict) and "key" in a}
    return value if isinstance(value, dict) else {}


def said_in(attrs: dict, *names: str) -> list:
    """Messages that were flattened into numbered attributes: llm.input_messages.0.message.role and the like."""
    found: dict = {}
    for key, value in attrs.items():
        for name in names:
            m = key.startswith(name + ".") and re.fullmatch(r"(\d+)\.(?:message\.)?(role|content)", key[len(name) + 1:])
            if m:
                found.setdefault(int(m.group(1)), {})[m.group(2)] = value
    return [{"role": "unknown", **found[n]} for n in sorted(found)]


def rows_of(answer: dict) -> list:
    """A query answer keeps the column names apart from the values."""
    rows, columns = answer.get("rows") or [], answer.get("columns") or []
    if columns and isinstance(rows, list) and rows and isinstance(rows[0], list):
        names = [c if isinstance(c, str) else c.get("name") for c in columns]
        return [dict(zip(names, r)) for r in rows]
    return rows


def place(value: Any) -> int | None:
    """A step number, also when it was written as "step-3"."""
    m = re.fullmatch(r"\D*(\d+)(?:\.0+)?\D*", str(value))
    return int(m.group(1)) if m else None


def spans_in(document: Any, trace_id: str = "") -> Iterator[dict]:
    """Every span in the document, however deep it was wrapped, with the names we use."""
    if isinstance(document, list):
        for item in document:
            yield from spans_in(item, trace_id)
    if not isinstance(document, dict):
        return
    row = {snake(k): v for k, v in document.items()}
    if "step_index" in row:
        row["step_index"] = place(row["step_index"])
    own = str(row.get("trace_id") or trace_id or row.get("run_id") or row.get("id") or "")
    inside = [rows_of(row) if k == "rows" else row[k] for k in WRAPPERS if isinstance(row.get(k), (list, dict))]
    if row.get("span_id") or not inside and own and not all(isinstance(v, list) for v in row.values()):
        yield {**row, "trace_id": own or "run"}
    elif inside:
        for part in inside:
            yield from spans_in(part, own)
    else:                       # {"run-1": [spans], "run-2": [spans]}
        for name, part in document.items():
            if isinstance(part, (list, dict)):
                yield from spans_in(part, str(name))


def step_from_span(row: dict, fallback_index: int) -> Step:
    attrs = facts_of(row.get("attributes"))
    get = lambda *n, default="": _first(row, *n, default=_first(attrs, *n, default=default))
    kind = str(row.get("kind") or row.get("span_kind") or "").upper()
    if not kind or kind.isdigit() or kind.startswith("SPAN_KIND_") or kind in {"INTERNAL", "CLIENT", "CUSTOM"}:      # what OpenTelemetry calls a kind says nothing here
        kind = str(_first(attrs, "openinference.span.kind", "fi.span.kind", "gen_ai.span.kind", "span_kind", "gen_ai.operation.name", default="CUSTOM")).upper()
    kind = KIND_NAMES.get(kind, kind)
    tool = str(get("tool_name", "tool.name", "gen_ai.tool.name"))
    if kind == "CUSTOM" and tool:
        kind = "TOOL"
    acts = bool(tool) or kind in ACTING      # what goes into a tool or a retriever is a question, what comes out is a result
    papers = [text_of(attrs[k]) for k in sorted((k for k in attrs if re.fullmatch(r"retrieval\.documents\.\d+\.document\.content", k)), key=lambda k: int(k.split(".")[2]))]
    index, state = place(row.get("step_index")), row.get("status")
    state = state if isinstance(state, dict) else {"code": state}
    code = str(state.get("code") or "").upper()
    broke = next((facts_of(e.get("attributes")).get("exception.message") for e in row.get("events") or [] if isinstance(e, dict) and e.get("name") == "exception"), "")
    messages = _messages(get("input_messages", "gen_ai.input.messages", default=[])) or said_in(attrs, "llm.input_messages", "gen_ai.input.messages", "gen_ai.prompt")
    heard = "" if acts or messages else get("input.value", "input_text")
    if heard:
        messages = [m for m in _messages(heard) if "content" in m] or [{"role": "unknown", "content": text_of(heard)}]
    answers = [text_of(m.get("content")) for m in said_in(attrs, "llm.output_messages", "gen_ai.output.messages", "gen_ai.completion")]
    return Step(
        index=fallback_index if index is None else index,
        span_id=str(row.get("span_id") or fallback_index),
        kind=kind,
        name=str(row.get("name") or ""),
        agent=str(get("agent_name", "gen_ai.agent.name")),
        tool=tool,
        status=STATES.get(code, code),
        status_message=text_of(get("status_message", "error_message", "exception.message") or state.get("message") or broke),
        messages=messages,
        output=text_of(get("output_text", "output.value" if not acts else "output_text", "gen_ai.output.messages") or "\n".join(a for a in answers if a)),
        args=text_of(get("tool_args", "tool.arguments", "gen_ai.tool.call.arguments", *(("input.value", "input_text") if acts else ()))),
        result=text_of(get("tool_result", "tool.result", "gen_ai.tool.call.result", *(("output.value", "output_text", "retrieval.documents") if acts else ())) or "\n".join(papers)),
        parent=row.get("parent_span_id") or None,
        start_ns=int(row.get("start_ns") or nanos(_first(row, *CLOCKS))),
        attributes=attrs,
    )


def runs_from_spans(rows: Iterable[dict]) -> list:
    grouped: dict = {}
    for row in rows:
        if not row.get("start_ns"):
            row = {**row, "start_ns": nanos(_first(row, *CLOCKS))}
        grouped.setdefault(str(row.get("trace_id")), []).append(row)
    runs = []
    for trace_id, spans in grouped.items():
        if len(spans) > 1 and len({str(s.get("step_index")) for s in spans}) == 1:      # TrajectDB answers 0 for every span that came without a number
            spans = [{k: v for k, v in s.items() if k != "step_index"} for s in spans]
        indexed = all(s.get("step_index") not in (None, "") for s in spans)
        order = (lambda s: (int(s["step_index"]), int(s.get("start_ns") or 0))) if indexed else (
            lambda s: int(s.get("start_ns") or 0))
        steps = [step_from_span(s, i) for i, s in enumerate(sorted(spans, key=order))]
        root = next((s for s in steps if s.parent is None and s.kind in {"AGENT", "CHAIN"}), None)
        has_children = root and any(s.parent for s in steps)
        body = [s for s in steps if not (has_children and s is root)]
        if not indexed:         # a missing number must not collide with a recorded one
            taken = {int(s["step_index"]) for s in spans if s.get("step_index") not in (None, "")}
            by_id, last = {str(s.get("span_id")): s for s in spans}, -1
            for s in ([root] if has_children else []) + body:
                if by_id.get(s.span_id, {}).get("step_index") in (None, ""):
                    s.index = next(n for n in range(last + 1, last + len(taken) + 2) if n not in taken)
                last = max(last, s.index)
        opening = [m for s in ([root] if has_children else []) + body for m in s.messages]
        if opening and opening[0].get("role") == "unknown" and all(m.get("role") != "user" for m in opening):
            opening[0]["role"] = "user"         # nobody is named, so whoever spoke first asked for the job
        runs.append(Run(trace_id, body, root if has_children else None))
    return runs


def load_runs(document: Any) -> list:
    """Accepts spans in a list, one per line, grouped by run, as OpenTelemetry writes them, or as a query returns them."""
    if isinstance(document, str):
        from .sessions import session_spans

        spans = session_spans(document)
        if spans is not None:
            return runs_from_spans(spans)
        try:
            document = json.loads(document)
        except ValueError:
            document = [json.loads(line) for line in document.splitlines() if line.strip()]
    return runs_from_spans(spans_in(document))
