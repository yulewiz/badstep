"""TrajectDB over its HTTP API: read runs, compare them, write findings back."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

from .model import load_runs

PAGE = 5000
# SELECT * leaves the large columns out, so every one we need is named.
COLUMNS = ("trace_id, span_id, parent_span_id, name, kind, agent_name, tool_name, status, status_message, step_index, start_ns, end_ns, "
           "input_text, output_text, tool_args, tool_result, attributes")


class Refused(RuntimeError):
    def __init__(self, code: int, text: str):
        super().__init__(text)
        self.code = code


class TrajectDB:
    def __init__(self, url: str = "http://127.0.0.1:4318", key: str = "", timeout: float = 30):
        self.url, self.key, self.timeout = url.rstrip("/"), key, timeout

    def call(self, path: str, body: dict | None = None, once: str = "") -> dict:
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Content-Type": "application/json"}
        if once:                # the same write sent twice is stored once
            headers["Idempotency-Key"] = once
        if self.key:
            headers["Authorization"] = f"Bearer {self.key}"
        try:
            with urllib.request.urlopen(urllib.request.Request(self.url + path, data, headers), timeout=self.timeout) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            raise Refused(e.code, f"TrajectDB refused {path}: {e.read().decode(errors='replace')[:300]}") from None
        except urllib.error.URLError as e:
            raise RuntimeError(f"No TrajectDB at {self.url}: {e.reason}") from None
        return json.loads(raw) if raw.strip() else {}

    post = call

    def query(self, text: str) -> list:
        answer = self.post("/api/v1/query", {"query": text})
        rows, columns = answer.get("rows", []), answer.get("columns", [])
        if rows and isinstance(rows[0], list):
            names = [c if isinstance(c, str) else c.get("name") for c in columns]
            rows = [dict(zip(names, r)) for r in rows]
        return rows

    def load(self, spans: list) -> None:
        for i in range(0, len(spans), 500):
            self.post("/api/v1/spans/batch", {"spans": spans[i: i + 500]})
        self.post("/api/v1/admin/flush", {})

    def trace_ids(self, project: str | None = None) -> list:
        where = f" WHERE project_id = {quoted(project)}" if project else ""
        return [r["trace_id"] for r in self.query(f"SELECT DISTINCT trace_id FROM spans{where} ORDER BY trace_id LIMIT 100000")]

    def runs(self, project: str | None = None, trace_id: str | None = None) -> list:
        """Whole traces with message roles, or plain columns when the key may not read those."""
        ids = [trace_id] if trace_id else self.trace_ids(project)
        spans = []
        for tid in ids:
            try:
                spans += self.call(f"/api/v1/traces/{urllib.parse.quote(tid, safe='')}").get("spans", [])
            except Refused as e:
                if e.code in (401, 403):
                    return load_runs(self.rows(project, trace_id))
                raise
        return load_runs(spans)

    def rows(self, project: str | None = None, trace_id: str | None = None) -> list:
        conds = [f"{k} = {quoted(x)}" for k, x in (("project_id", project), ("trace_id", trace_id)) if x]
        where = " WHERE " + " AND ".join(conds) if conds else ""
        rows, opened = [], set()
        while True:
            page = self.query(f"SELECT {COLUMNS} FROM spans{where} ORDER BY trace_id, step_index, span_id LIMIT {PAGE} OFFSET {len(rows)}")
            for r in page:
                if r.get("input_text"):     # this column has lost its roles: only the opening text is taken for the user's
                    first = r["trace_id"] not in opened
                    opened.add(r["trace_id"])
                    r["input_messages"] = [{"role": "user" if first else "unknown", "content": r.pop("input_text")}]
            rows += page
            if len(page) < PAGE:
                return rows


def quoted(text: str) -> str:
    return "'" + str(text).replace("'", "''") + "'"
