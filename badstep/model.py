"""One shape for a recorded run, whatever recorder it came from."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any, Iterable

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


def data_of(value: Any) -> Any:
    """Structure from JSON, a table, or key: value lines. None for prose."""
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


def step_from_span(row: dict, fallback_index: int) -> Step:
    attrs = row.get("attributes") or {}
    if isinstance(attrs, str):
        attrs = parsed(attrs) or {}
    get = lambda *n, default="": _first(row, *n, default=_first(attrs, *n, default=default))
    kind = str(get("kind", "openinference.span.kind", "span_kind", default="CUSTOM")).upper()
    tool = str(get("tool_name", "tool.name", "gen_ai.tool.name"))
    if kind in {"CUSTOM", "INTERNAL", "CLIENT"} and tool:
        kind = "TOOL"
    index = row.get("step_index")
    return Step(
        index=int(index) if index not in (None, "") else fallback_index,
        span_id=str(row.get("span_id") or fallback_index),
        kind=kind,
        name=str(row.get("name") or ""),
        agent=str(get("agent_name", "gen_ai.agent.name")),
        tool=tool,
        status=str(row.get("status") or "UNSET").upper(),
        status_message=text_of(get("status_message", "error_message", "exception.message")),
        messages=_messages(get("input_messages", "gen_ai.input.messages", default=[])),
        output=text_of(get("output_text", "output.value" if not tool else "output_text", "gen_ai.output.messages")),
        args=text_of(get("tool_args", "tool.arguments", "gen_ai.tool.call.arguments", "input.value" if tool else "tool_args")),
        result=text_of(get("tool_result", "tool.result", "gen_ai.tool.call.result", "output.value" if tool else "tool_result")),
        parent=row.get("parent_span_id") or None,
        start_ns=int(row.get("start_ns") or 0),
        attributes=attrs if isinstance(attrs, dict) else {},
    )


def runs_from_spans(rows: Iterable[dict]) -> list:
    grouped: dict = {}
    for row in rows:
        grouped.setdefault(str(row.get("trace_id")), []).append(row)
    runs = []
    for trace_id, spans in grouped.items():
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
        runs.append(Run(trace_id, body, root if has_children else None))
    return runs


def load_runs(document: Any) -> list:
    """Accepts {"spans": [...]}, a bare list of spans, or query rows."""
    if isinstance(document, str):
        document = json.loads(document)
    if isinstance(document, dict):
        document = document.get("spans") or document.get("rows") or document.get("data") or []
    return runs_from_spans(document)
