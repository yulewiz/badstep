"""A reason given on one run must reach the reader when it judges another run of the same project."""

import contextlib
import io
import json
import os
import unittest
from pathlib import Path
from unittest import mock

import badstep.__main__ as cli
from badstep.model import load_runs

SPANS = json.loads((Path(__file__).parent / "example.json").read_text(encoding="utf-8"))["spans"]


class Database:
    """Two projects. A person rejected one finding in each."""

    def runs(self, project=None, trace_id=None):
        return load_runs(SPANS)

    def trace_ids(self, project=None):
        return ["other-project"] if project == "other" else sorted({s["trace_id"] for s in SPANS})

    def call(self, path, body=None, once=""):
        def no(trace_id, reason):
            return {"name": "badstep", "label": "rejected", "trace_id": trace_id, "comment": json.dumps({"kind": "loop", "claim": "It asked twice.", "reason": reason})}
        return {"annotations": [no("circles", "the queue needs polling"), no("other-project", "none of our business")]}


class Memory(unittest.TestCase):
    def test_a_lesson_travels_to_a_run_it_was_not_given_on(self):
        heard = []

        class Model:
            name = "stand-in"

            def ask(self, orders, evidence):
                heard.append(orders)
                return '{"failed": false, "step": null}'

        def find(*more):
            with mock.patch.dict(os.environ, {"FI_API_KEY": "", "FI_SECRET_KEY": ""}), mock.patch.object(cli, "server", lambda args: Database()), \
                    mock.patch.object(cli.Model, "from_env", lambda: Model()), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["find", "--trace", "wrong-id", "--no-tracing", *more]), 0)
            return heard.pop()

        orders = find("--project", "dev")
        self.assertIn("the queue needs polling", orders)
        self.assertNotIn("none of our business", orders)
        self.assertNotIn("none of our business", find())        # the server holds two projects and nobody said which


if __name__ == "__main__":
    unittest.main()
