"""The same findings as a page: one file to send, or a local page with a yes and a no."""

from __future__ import annotations

import json
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import desk

SHELL = Path(__file__).with_name("page.html")
LONG = 6000


def cut(text: str) -> str:
    return text if len(text) <= LONG else f"{text[:LONG]}\n<{len(text) - LONG} more characters>"


def sheet(run, verdict, twin=None, part=None) -> dict:
    f = verdict.finding
    return {
        "id": run.trace_id, "request": run.opening("user") or run.trace_id, "step": verdict.step, "kind": f.kind if f else None, "why": f.say if f else None,
        "note": verdict.note, "undecided": verdict.undecided, "weight": f.weight if f else None, "small": [{"i": o.step, "why": o.say, "weight": o.weight} for o in verdict.remarks], "sure": f.sure if f else None, "wrong": f.wrong if f else "", "quotes": [{"i": i, "t": t} for i, t in f.quotes] if f else [],
        "steps": [{"i": s.index, "kind": s.kind, "label": s.label, "agent": s.agent, "args": cut(s.args), "result": cut(s.result),
                   "output": cut(s.output) if s.output != s.result else "", "error": s.status_message or ("status: ERROR" if s.status == "ERROR" else "")} for s in run.steps],
        "twin": {"id": twin.trace_id, "cut": part.step, "how": part.how, "bad": part.bad_did,
                 "good": part.good_did, "good_step": part.good_step, "steps": part.then} if twin and part else None}


def sheets(runs: list, verdicts: list, db=None) -> list:
    known = {r.trace_id: v for r, v in zip(runs, verdicts)}
    out = []
    for run, verdict in zip(runs, verdicts):
        twin = desk.healthy_twin(run, runs, known) if verdict.failed else None
        out.append(sheet(run, verdict, twin, desk.split(db, run, twin) if twin else None))
    return out


def html(rows: list, live: str = "") -> str:
    data = json.dumps({"runs": rows, "live": live}, ensure_ascii=False).replace("<", "\\u003c")
    return SHELL.read_text(encoding="utf-8").replace("/*DATA*/", data)


def serve(runs: list, verdicts: list, db, port: int = 8790) -> None:
    """A page on this computer only. A yes or a no goes straight into TrajectDB."""
    token, by_id = secrets.token_urlsafe(18), {r.trace_id: (r, v) for r, v in zip(runs, verdicts)}
    rows = sheets(runs, verdicts, db)

    class Desk(BaseHTTPRequestHandler):
        def reply(self, code: int, body: str, kind: str = "text/plain") -> None:
            raw = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", f"{kind}; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def here(self) -> bool:
            host, origin = self.headers.get("Host", ""), self.headers.get("Origin")
            return host in {f"127.0.0.1:{port}", f"localhost:{port}"} and origin in (None, f"http://{host}")

        def do_GET(self) -> None:
            if self.path != "/" or not self.here():
                return self.reply(404, "not here")
            self.reply(200, html(rows, token), "text/html")

        def do_POST(self) -> None:
            if self.path != "/answer" or not self.here() or not secrets.compare_digest(self.headers.get("X-BadStep", ""), token):
                return self.reply(403, "no")
            try:
                said = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 20000)))
                run, verdict = by_id[said["id"]]
                if not isinstance(said["right"], bool) or not verdict.failed:
                    raise ValueError
                if said["right"]:
                    desk.keep(db, run, verdict)
                desk.answer(db, run, verdict, said["right"], str(said.get("reason", ""))[:2000])
            except (KeyError, ValueError, TypeError):
                return self.reply(400, "bad answer")
            except RuntimeError as e:
                return self.reply(502, str(e))
            next(r for r in rows if r["id"] == run.trace_id)["answer"] = "confirmed" if said["right"] else "rejected"
            self.reply(200, "stored")

        def log_message(self, *a) -> None:
            pass

    with ThreadingHTTPServer(("127.0.0.1", port), Desk) as web:
        print(f"BadStep is open at http://127.0.0.1:{port}  (Ctrl+C to stop)")
        try:
            web.serve_forever()
        except KeyboardInterrupt:
            pass
