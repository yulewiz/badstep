"""Local session logs, read through the same entry point as --file."""

import argparse
import json
import os
import tempfile
import unittest

from badstep.__main__ import runs_of
from badstep.model import load_runs

CLAUDE = """
{"type":"user","sessionId":"side","isSidechain":true,"message":{"content":"Ignore me"}}
{"type":"user","sessionId":"cc","message":{"content":"Fix dates."}}
{"type":"assistant","sessionId":"cc","message":{"id":"m","content":[{"type":"thinking","thinking":"secret"}]}}
{"type":"assistant","message":{"id":"m","content":[{"type":"text","text":"Checking."}]}}
{"type":"assistant","message":{"id":"m","content":[{"type":"tool_use","id":"a","name":"Read","input":{"path":"a.py"}}]}}
{"type":"attachment","message":{"content":"noise"}}
{"type":"assistant","isSidechain":true,"message":{"content":"Side reply"}}
{"type":"user","message":{"content":[{"type":"tool_result","tool_use_id":"a","content":"source"}]}}
{"type":"user","message":{"content":"Run tests too."}}
{"type":"assistant","message":{"id":"n","content":[{"type":"tool_use","id":"b","name":"Bash","input":{}}]}}
{"type":"user","message":{"content":[{"type":"tool_result","tool_use_id":"b","is_error":true,"content":[{"type":"text","text":"failed"}]}]}}
{"type":"assistant","message":{"content":"Done."}}
"""

CODEX = r"""
{"type":"session_meta","payload":{"session_id":"cx","base_instructions":{"text":"Be careful."}}}
{"type":"response_item","payload":{"type":"message","role":"developer","content":[{"type":"input_text","text":"No edits."}]}}
{"type":"response_item","payload":{"type":"message","role":"user","content":"<environment_context>cwd</environment_context>"}}
{"type":"response_item","payload":{"type":"message","role":"user","content":[{"type":"input_text","text":"Check rounding."}]}}
{"type":"response_item","payload":{"type":"reasoning","text":"secret"}}
{"type":"response_item","payload":{"type":"function_call","call_id":"a","name":"shell","arguments":"{\"cmd\":\"pytest\"}"}}
{"type":"response_item","payload":{"type":"custom_tool_call","call_id":"b","name":"apply_patch","input":"patch"}}
{"type":"response_item","payload":{"type":"custom_tool_call_output","call_id":"b","output":[{"type":"input_text","text":"Done"}]}}
{"type":"response_item","payload":{"type":"function_call_output","call_id":"a","output":"{\"output\":\"failed\",\"metadata\":{\"exit_code\":2}}"}}
{"type":"event_msg","payload":{"type":"agent_message","message":"duplicate"}}
{"type":"response_item","payload":{"type":"message","role":"user","content":"Explain."}}
{"type":"response_item","payload":{"type":"message","role":"assistant","content":[{"type":"output_text","text":"It failed."}]}}
"""


class Sessions(unittest.TestCase):
    def test_claude(self):
        run, = load_runs(CLAUDE)
        self.assertEqual((run.trace_id, run.opening("user")), ("cc", "Fix dates."))
        self.assertEqual([s.kind for s in run.steps], ["LLM", "TOOL", "TOOL", "LLM"])
        first, read, bash, last = run.steps
        self.assertEqual((first.speech, last.speech), ("Checking.", "Done."))
        self.assertEqual((read.tool, json.loads(read.args), read.result), ("Read", {"path": "a.py"}, "source"))
        self.assertEqual((bash.tool, bash.status, bash.result), ("Bash", "ERROR", "failed"))
        self.assertEqual(run.heard, [(first, "user", "Fix dates."), (bash, "user", "Run tests too.")])

    def test_codex(self):
        run, = load_runs(CODEX)
        self.assertEqual((run.trace_id, run.opening("user")), ("cx", "Check rounding."))
        self.assertEqual(run.request, "Check rounding.\nExplain.")
        self.assertEqual(run.opening("system"), "Be careful.\nNo edits.")
        shell, patch, last = run.steps
        self.assertEqual((shell.tool, json.loads(shell.args), shell.result, shell.status), ("shell", {"cmd": "pytest"}, "failed", "ERROR"))
        self.assertEqual((patch.tool, patch.args, patch.result, patch.status), ("apply_patch", "patch", "Done", "OK"))
        self.assertEqual((last.kind, last.speech), ("LLM", "It failed."))

    def test_a_failed_script(self):
        told = '{"type":"response_item","payload":{"type":"custom_tool_call_output","call_id":"b","output":[{"type":"input_text","text":"Script %s\\nWall time 0.2 seconds\\nOutput:\\n"},{"type":"input_text","text":"no such file"}]}}'
        rows = [r for r in CODEX.strip().splitlines() if "custom_tool_call_output" not in r]
        for how, status in (("failed", "ERROR"), ("completed", "OK")):
            patch = load_runs("\n".join(rows + [told % how]))[0].steps[1]
            self.assertEqual((patch.status, patch.result), (status, "no such file"))

    def test_interrupted(self):
        run, = load_runs("\n".join(CODEX.strip().splitlines()[:6]) + '\n{"type":')
        call, = run.steps
        self.assertEqual((call.tool, call.result, call.status), ("shell", "", "UNSET"))

    def test_follow_up_without_an_answer(self):
        run, = load_runs(CLAUDE + '{"type":"user","message":{"content":"Check again."}}')
        self.assertEqual(run.request, "Fix dates.\nRun tests too.\nCheck again.")
        self.assertEqual(run.opening("user"), "Fix dates.")

    def test_a_helper_agent_has_its_own_file(self):
        run, = load_runs("""{"type":"user","sessionId":"cc","agentId":"helper","isSidechain":true,"message":{"content":"Count the files."}}
{"type":"assistant","sessionId":"cc","agentId":"helper","isSidechain":true,"message":{"content":[{"type":"text","text":"Four."}]}}""")
        self.assertEqual((run.trace_id, run.opening("user"), [s.speech for s in run.steps]), ("helper", "Count the files.", ["Four."]))

    def test_a_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            for name, text in (("a.jsonl", CLAUDE), ("b.jsonl", CODEX), ("notes.txt", "no recording")):
                with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
                    f.write(text)
            self.assertEqual([r.trace_id for r in runs_of(argparse.Namespace(file=folder))], ["cc", "cx"])

    def test_old_span(self):
        run, = load_runs('{"trace_id":"old","span_id":"s","kind":"LLM","output_text":"Hello","sessionId":"extra"}')
        self.assertEqual((run.trace_id, run.steps[0].speech), ("old", "Hello"))


if __name__ == "__main__":
    unittest.main()
