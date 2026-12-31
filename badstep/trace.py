"""BadStep's own work as traces in Future AGI. Off unless FI_API_KEY and FI_SECRET_KEY are both set.

Spoken as OTLP over HTTP in JSON, so nothing has to be installed. A lost trace never stops or changes a verdict.
"""

from __future__ import annotations

import json
import os
import secrets
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from contextvars import ContextVar

CLOUD = "https://api.futureagi.com"
FULL = 4_000_000        # bytes in one request, the collector takes 16 MiB
LONGEST = 200_000       # characters in one value

_BEGAN = time.time_ns() - time.perf_counter_ns()
_now: ContextVar = ContextVar("badstep_span", default=None)


def clock() -> int:
    """Wall time fine enough to keep short steps in order, also on Windows."""
    return _BEGAN + time.perf_counter_ns()


def _value(v):
    if isinstance(v, bool):
        return {"boolValue": v}
    if isinstance(v, int):
        return {"intValue": str(v)}
    if isinstance(v, float):
        return {"doubleValue": v}
    text = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    return {"stringValue": text if len(text) <= LONGEST else text[:LONGEST] + " ..."}


def _pairs(d: dict) -> list:
    return [{"key": k, "value": _value(v)} for k, v in d.items() if v is not None]


class Span:
    def __init__(self, name: str, kind: str, parent: "Span | None"):
        self.name, self.parent = name, parent
        self.trace_id = parent.trace_id if parent else secrets.token_hex(16)
        self.span_id, self.start, self.end = secrets.token_hex(8), clock(), 0
        self.facts, self.error = {"fi.span.kind": kind}, ""

    def note(self, **facts) -> None:
        """input, output and any attribute, dots written as two underscores."""
        for k, v in facts.items():
            self.facts[{"input": "input.value", "output": "output.value"}.get(k, k.replace("__", "."))] = v

    def as_otlp(self) -> dict:
        d = {"traceId": self.trace_id, "spanId": self.span_id, "name": self.name, "kind": 1, "startTimeUnixNano": str(self.start),
             "endTimeUnixNano": str(self.end), "attributes": _pairs(self.facts), "status": {"code": 2, "message": self.error} if self.error else {"code": 1}}
        if self.parent:
            d["parentSpanId"] = self.parent.span_id
        return d


class Nothing:
    def note(self, **facts) -> None:
        pass


class Tracer:
    def __init__(self, url: str = CLOUD, key: str = "", secret: str = "", project: str = "badstep", timeout: float = 10):
        self.url, self.key, self.secret, self.project, self.timeout = url.rstrip("/"), key, secret, project, timeout
        self.session, self.done, self.lock, self.sent, self.lost = f"badstep-{secrets.token_hex(4)}", [], threading.Lock(), 0, ""

    @classmethod
    def from_env(cls) -> "Tracer | None":
        e = os.environ
        if not (e.get("FI_API_KEY") and e.get("FI_SECRET_KEY")):
            return None
        return cls(e.get("FI_TRACES_URL") or e.get("FI_BASE_URL") or CLOUD, e["FI_API_KEY"], e["FI_SECRET_KEY"], e.get("BADSTEP_FI_PROJECT", "badstep"))

    @property
    def address(self) -> str:
        return self.url if self.url.endswith("/v1/traces") else self.url + "/tracer/v1/traces"

    def flush(self) -> None:
        """Sends what is finished. Whatever goes wrong here is told, never raised."""
        with self.lock:
            spans, self.done = self.done, []
        try:
            batch, size = [], 0
            for s in spans:
                one = json.dumps(s.as_otlp(), ensure_ascii=False)
                if batch and size + len(one.encode()) > FULL:
                    self.send(batch)
                    batch, size = [], 0
                batch.append(one)
                size += len(one.encode())
            if batch:
                self.send(batch)
        except Exception as e:
            self.miss(f"the trace could not be sent ({type(e).__name__})")

    def miss(self, why: str) -> None:
        if why != self.lost:
            print(f"badstep: {why}. The findings are not affected.", file=sys.stderr)
        self.lost = why

    def send(self, spans: list) -> None:
        where = urllib.parse.urlsplit(self.address)
        if where.scheme != "https" and where.hostname not in ("127.0.0.1", "localhost", "::1"):
            return self.miss("traces go to https addresses only, nothing was sent")
        about = json.dumps(_pairs({"project_name": self.project, "project_type": "observe", "service.name": "badstep"}))
        body = f'{{"resourceSpans":[{{"resource":{{"attributes":{about}}},"scopeSpans":[{{"scope":{{"name":"badstep"}},"spans":[{",".join(spans)}]}}]}}]}}'
        req = urllib.request.Request(self.address, body.encode(), {"Content-Type": "application/json", "X-Api-Key": self.key, "X-Secret-Key": self.secret})
        try:
            with _straight.open(req, timeout=self.timeout) as r:
                said = json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return self.miss(f"the trace server answered {e.code}" + (", check the two keys" if e.code in (401, 403) else ""))
        except OSError:
            return self.miss("the trace server could not be reached")
        partly = (said.get("partialSuccess") or {}) if isinstance(said, dict) else {}
        refused = int(partly.get("rejectedSpans") or 0)
        self.sent += len(spans) - refused
        if refused:
            self.miss(f"the trace server refused {refused} spans")


class _Stay(urllib.request.HTTPRedirectHandler):
    """The keys go to the address that was asked for and to no other."""

    def redirect_request(self, *a, **k):
        return None


_straight = urllib.request.build_opener(_Stay)
tracer: Tracer | None = None


def flush() -> None:
    if tracer is not None:
        tracer.flush()


@contextmanager
def span(name: str, kind: str = "CHAIN", **facts):
    """One piece of work. Inside it, `note` adds what came out."""
    to = tracer
    if to is None:
        yield Nothing()
        return
    here = Span(name, kind, _now.get())
    here.note(session__id=to.session, **facts)
    back = _now.set(here)
    try:
        yield here
    except Exception as e:
        here.error = type(e).__name__      # the text of an error can hold more than the user meant to send
        raise
    finally:
        _now.reset(back)
        here.end = clock()
        with to.lock:
            to.done.append(here)


def note(**facts) -> None:
    here = _now.get()
    if here is not None:
        here.note(**facts)


@contextmanager
def tracing(wanted: bool = True):
    """Turns tracing on for one command when the keys are there, and says so: the runs leave this computer."""
    global tracer
    tracer = Tracer.from_env() if wanted else None
    if tracer:
        print(f"badstep: tracing to {urllib.parse.urlsplit(tracer.address).hostname}, project {tracer.project!r}. The runs that are read are sent along. --no-tracing turns this off.", file=sys.stderr)
    try:
        yield tracer
    finally:
        if tracer:
            tracer.flush()
            print(f"badstep: {tracer.sent} spans stored there in session {tracer.session}" + (", the rest was lost" if tracer.lost else ""), file=sys.stderr)
        tracer = None
