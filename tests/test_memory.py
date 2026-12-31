"""A reason given on one run must reach the reader when it judges another run of the same project."""

import contextlib
import io
import json
import os
import unittest
from pathlib import Path
from unittest import mock

import badstep.__main__ as cli
from badstep import desk
from badstep.find import Verdict, judge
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


class Scores:
    """Keeps scores the way TrajectDB does: the same id on another step is another row."""

    def __init__(self):
        self.rows = {}

    def query(self, text):
        return [{"span_id": span} for (mine, span) in self.rows if repr(mine) in text]

    def post(self, path, body, once=""):
        for s in body.get("scores", []):
            at = s["score_id"], s.get("span_id") or ""
            self.rows.pop(at, None)
            if not s.get("is_deleted"):
                self.rows[at] = s["label"]

    call = post


class Stored(unittest.TestCase):
    def test_one_finding_per_run_and_none_after_a_no(self):
        db, run = Scores(), next(r for r in load_runs(SPANS) if r.trace_id == "wrong-id")
        verdict = judge(run)
        desk.keep(db, run, verdict)
        verdict.finding.step = 1
        desk.keep(db, run, verdict)
        self.assertEqual(list(db.rows.values()), ["wrong_argument"])
        desk.keep(db, run, Verdict("wrong-id", False))
        self.assertEqual(list(db.rows.values()), ["healthy"])
        desk.keep(db, run, verdict)
        desk.answer(db, run, verdict, False, "this order is right")
        self.assertEqual(db.rows, {})

    def test_loading_an_empty_server(self):
        got = []
        with mock.patch.object(cli, "server", lambda args: mock.Mock(load=got.extend)), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            here = Path(__file__).parent
            self.assertEqual(cli.main(["load", str(here / "example.json"), "--project", "shop"]), 0)
            self.assertEqual({s["project_id"] for s in got}, {"shop"})
            self.assertEqual(cli.main(["load", str(here.parent / "demo" / "answers.json")]), 2)


class Missing(unittest.TestCase):
    """No runs is not the same as no failures."""

    def said(self, *argv, projects=()):
        empty, told = mock.Mock(runs=lambda project: [], projects=lambda: list(projects)), io.StringIO()
        with mock.patch.object(cli, "server", lambda args: empty), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(told):
            self.assertEqual(cli.main([*argv, "--rules-only"]), 2)
        return told.getvalue()

    def test_an_empty_server(self):
        self.assertIn("badstep load", self.said("find"))

    def test_a_project_nobody_has(self):
        self.assertIn("shop, support", self.said("find", "--project", "shpo", projects=("shop", "support")))

    def test_a_run_nobody_has(self):
        self.assertIn("nobody", self.said("find", "--file", str(Path(__file__).parent / "example.json"), "--trace", "nobody"))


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
