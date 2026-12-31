"""Tracing against a stand-in collector on this computer. No key, no network."""

import io
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).parents[1])]

from test_reader import FALLS, FINE, STANDS, Says, blame, run_of  # noqa: E402

from badstep import trace  # noqa: E402
from badstep.__main__ import main  # noqa: E402
from badstep.reader import read, read_all  # noqa: E402


class Collector(BaseHTTPRequestHandler):
    got, answer = [], 200

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        type(self).got.append((self.path, dict(self.headers), body.decode()))
        self.send_response(type(self).answer)
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *a):
        pass


class Tracing(unittest.TestCase):
    def setUp(self):
        Collector.got, Collector.answer = [], 200
        self.server = HTTPServer(("127.0.0.1", 0), Collector)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.env = {"FI_BASE_URL": f"http://127.0.0.1:{self.server.server_port}", "FI_API_KEY": "the-key", "FI_SECRET_KEY": "the-secret"}
        quiet = mock.patch("sys.stderr")
        quiet.start()
        self.addCleanup(quiet.stop)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def spans(self):
        return [s for _, _, body in Collector.got for s in json.loads(body)["resourceSpans"][0]["scopeSpans"][0]["spans"]]

    def test_one_run_is_one_whole_trace(self):
        with mock.patch.dict(os.environ, self.env, clear=True), trace.tracing():
            read_all([run_of("wrong-id"), run_of("right-id")], Says(blame(2, (2, "ORD-99999")), blame(2, (2, "ORD-48231")), STANDS, FINE), workers=1)
        path, headers, body = Collector.got[0]
        self.assertEqual((path, headers["X-Api-Key"], headers["X-Secret-Key"]), ("/tracer/v1/traces", "the-key", "the-secret"))
        self.assertNotIn("the-secret", body)
        self.assertIn('"project_name"', body)
        spans = self.spans()
        self.assertEqual(len({s["traceId"] for s in spans}), 2)
        first = [s for s in spans if s["traceId"] == spans[0]["traceId"]]
        self.assertEqual([s["name"] for s in sorted(first, key=lambda s: int(s["startTimeUnixNano"]))],
                         ["badstep.judge", "rules", "reader.accuse", "check quotes", "reader.accuse", "check quotes", "reader.defend", "reader.weigh"])
        root = next(s for s in first if "parentSpanId" not in s)
        self.assertTrue(all(s.get("parentSpanId", root["spanId"]) == root["spanId"] for s in first))
        self.assertTrue(all(int(s["endTimeUnixNano"]) >= int(s["startTimeUnixNano"]) for s in first))

    def test_off_without_keys_and_on_request(self):
        for env, wanted in (({}, True), (self.env, False)):
            with mock.patch.dict(os.environ, env, clear=True), trace.tracing(wanted):
                read(run_of("right-id"), Says(FINE))
        self.assertEqual(Collector.got, [])

    def test_a_dead_collector_changes_nothing(self):
        plain = read(run_of("wrong-id"), Says(blame(2, (2, "ORD-48231")), STANDS)).as_dict()
        for port, answer in ((self.server.server_port, 500), (9, 200)):
            Collector.answer = answer
            with mock.patch.dict(os.environ, {**self.env, "FI_BASE_URL": f"http://127.0.0.1:{port}"}, clear=True), trace.tracing() as t:
                self.assertEqual(read(run_of("wrong-id"), Says(blame(2, (2, "ORD-48231")), STANDS)).as_dict(), plain)
            self.assertTrue(t.lost)
            self.assertEqual(t.sent, 0)

    def test_a_failed_model_shows_as_an_error(self):
        with mock.patch.dict(os.environ, self.env, clear=True), trace.tracing():
            read_all([run_of("wrong-id")], Says("hm", "hm"))
        self.assertEqual({s["name"] for s in self.spans() if s["status"]["code"] == 2}, {"reader.accuse"})
        root = next(s for s in self.spans() if s["name"] == "badstep.judge")
        self.assertIn("badstep.fallback", [a["key"] for a in root["attributes"]])

    def test_keys_never_leave_for_another_address(self):
        for url in ("http://example.invalid", "ftp://example.invalid"):
            with mock.patch.dict(os.environ, {**self.env, "FI_BASE_URL": url}, clear=True), trace.tracing() as t, trace.span("one"):
                pass
            self.assertIn("https", t.lost)

    def test_score_counts_only_what_was_accused(self):
        here = Path(__file__).parent
        with tempfile.TemporaryDirectory() as d:
            for text, ok in (('{"wrong-id": 2, "right-id": null}', 0), ('{"wrong-id": {"failed": true, "step": 9, "also_ok": [2]}}', 0),
                             ('{"wrong-id": [null]}', 2), ('{"nobody": 1}', 2), ('{"wrong-id": 2, "wrong-id": 1}', 2)):
                (Path(d) / "a.json").write_text(text)
                with mock.patch("sys.stdout", io.StringIO()) as out:
                    self.assertEqual(main(["score", str(Path(d) / "a.json"), "--file", str(here / "example.json"), "--rules-only", "--no-tracing"]), ok, text)
                if not ok:
                    self.assertIn("exact step 1", out.getvalue())

    def test_big_work_is_sent_in_parts(self):
        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(trace, "FULL", 3000), trace.tracing() as t:
            for _ in range(12):
                with trace.span("one", input="x" * 900):
                    pass
        self.assertGreater(len(Collector.got), 3)
        self.assertEqual((t.sent, len(self.spans())), (12, 12))


if __name__ == "__main__":
    unittest.main()
