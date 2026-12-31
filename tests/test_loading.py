"""The same runs, written down the way different recorders do it, must give the same verdicts."""

import json
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from badstep.find import judge
from badstep.model import load_runs

SPANS = json.loads((Path(__file__).parent / "example.json").read_text(encoding="utf-8"))["spans"]
GROUPED: dict = {}
for span in SPANS:
    GROUPED.setdefault(span["trace_id"], []).append(span)


def verdicts(document) -> dict:
    return {r.trace_id: (v.step if v.failed else None) for r in load_runs(document) for v in [judge(r)]}


def without(span: dict, *names: str, **more) -> dict:
    return {**{k: v for k, v in span.items() if k not in names}, **more}


def typed(value) -> dict:
    return {"stringValue": value if isinstance(value, str) else json.dumps(value)}


def otlp(span: dict, flat: bool) -> dict:
    facts = {"openinference.span.kind": span["kind"], "gen_ai.agent.name": span.get("agent_name", "")}
    if span.get("tool_name"):
        facts.update({"tool.name": span["tool_name"], "input.value": span.get("tool_args", ""), "output.value": span.get("tool_result", "")})
    elif span.get("output_text"):
        facts["output.value"] = span["output_text"]
    if flat:
        for n, m in enumerate(span.get("input_messages") or []):
            facts.update({f"llm.input_messages.{n}.message.role": m["role"], f"llm.input_messages.{n}.message.content": m["content"]})
    elif span.get("input_messages"):
        facts["gen_ai.input.messages"] = span["input_messages"]
    bad = span["status"] == "ERROR"
    return {"traceId": span["trace_id"], "spanId": span["span_id"], "parentSpanId": span.get("parent_span_id") or "", "name": span["name"], "kind": 1,
            "startTimeUnixNano": str(1767139200 * 10**9 + int(span.get("step_index") or 0) * 10**9),
            "attributes": [{"key": k, "value": typed(v)} for k, v in facts.items()],
            "status": {"code": 2, "message": span.get("status_message") or ""} if bad else {"code": 1}}


class Loading(unittest.TestCase):
    def same(self, document):
        self.assertEqual(verdicts(document), verdicts(SPANS))

    def test_the_example_has_both_kinds_of_run(self):
        said = verdicts(SPANS).values()
        self.assertEqual((len(said), sum(s is not None for s in said)), (26, 15))

    def test_runs_that_hold_their_spans(self):
        runs = [{"trace_id": t, "spans": [without(s, "trace_id") for s in spans]} for t, spans in GROUPED.items()]
        for document in (runs, {"traces": runs}, {"runs": runs}, GROUPED, {"data": SPANS, "rows": len(SPANS)}):
            self.same(document)

    def test_a_query_answer_with_its_columns_apart(self):
        names = sorted({k for s in SPANS for k in s})
        self.same({"columns": [{"name": n} for n in names], "rows": [[s.get(n) for n in names] for s in SPANS]})

    def test_one_span_or_one_run_per_line(self):
        self.same("\n".join(json.dumps(s) for s in SPANS) + "\n")
        self.same("\n".join(json.dumps({"trace_id": t, "spans": spans}) for t, spans in GROUPED.items()))

    def test_opentelemetry(self):
        for flat in (False, True):
            self.same({"resourceSpans": [{"scopeSpans": [{"spans": [otlp(s, flat) for s in SPANS]}]}]})

    def test_clock_times_and_no_step_numbers(self):
        def at(n, **seconds):
            return (datetime(2026, 12, 31, 9) + timedelta(seconds=n)).isoformat() + ".1234567Z"
        self.same([without(s, "step_index", "start_ns", start_time=at(int(s.get("step_index") or 0))) for s in reversed(SPANS)])

    def test_a_database_that_answers_zero_for_a_missing_step_number(self):
        self.same([{**s, "step_index": 0} for s in SPANS])

    def test_step_numbers_written_as_words(self):
        self.same([{**s, "step_index": f"step-{s['step_index']}"} if s.get("step_index") is not None else s for s in SPANS])

    def test_other_words_for_the_same_state(self):
        words = {"ERROR": "failed", "OK": "STATUS_CODE_OK"}
        self.same([{**s, "status": words[s["status"]], "kind": s["kind"].lower()} for s in SPANS])

    def test_a_request_without_a_role_is_still_the_request(self):
        run, = load_runs([{"trace_id": "a", "span_id": "1", "kind": "AGENT", "name": "agent", "attributes": {"input.value": "Refund order 5512."}},
                          {"trace_id": "a", "span_id": "2", "parent_span_id": "1", "kind": "LLM", "name": "chat", "output_text": "Done."}])
        self.assertEqual(run.opening("user"), "Refund order 5512.")

    def test_nothing_to_read(self):
        for document in ({}, [], "", {"spans": []}, {"error": "no such project"}):
            self.assertEqual(load_runs(document), [])

    def test_the_kind_may_be_called_span_kind(self):
        run = load_runs([{"trace_id": "r", "span_id": "s", "step_index": 1, "name": "search", "span_kind": "RETRIEVER", "tool_result": '{"ok": false, "error": "index offline"}'}])[0]
        self.assertEqual((run.steps[0].kind, judge(run).step), ("RETRIEVER", 1))

    def test_what_a_retriever_found_is_its_result(self):
        """Read as empty, it made healthy runs look as if they had worked without data."""
        ask = {"trace_id": "r", "span_id": "a", "step_index": 1, "kind": "LLM", "input_messages": [{"role": "user", "content": "What is the fee?"}], "output_text": "I will look."}
        end = {"trace_id": "r", "span_id": "c", "step_index": 3, "kind": "LLM", "output_text": "The fee is 12 EUR."}
        for found in ({"output_text": "The fee is 12 EUR."}, {"attributes": {"input.value": "fee", "output.value": "The fee is 12 EUR."}},
                      {"attributes": {"input.value": "fee", "retrieval.documents.0.document.content": "The fee is 12 EUR."}}):
            run = load_runs([ask, {"trace_id": "r", "span_id": "b", "step_index": 2, "kind": "RETRIEVER", "name": "search", **found}, end])[0]
            self.assertEqual(run.steps[1].result, "The fee is 12 EUR.")
            self.assertFalse(judge(run).failed)
            self.assertEqual(run.request, "What is the fee?")


if __name__ == "__main__":
    unittest.main()
