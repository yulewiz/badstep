"""What a coding agent reads and writes is full of values that are no facts about the run."""

import json
import unittest

from badstep.find import judge
from badstep.model import data_of, is_code, load_runs


def verdict(*steps, asked="Fix the date bug."):
    spans = [{"trace_id": "c", "span_id": str(n), "step_index": n, "kind": "TOOL", "tool_name": s[0], "tool_args": json.dumps(s[1]), "tool_result": s[2]} if len(s) == 3 else
             {"trace_id": "c", "span_id": str(n), "step_index": n, "kind": "LLM", "output_text": s[0]} for n, s in enumerate(steps, 1)]
    spans[0]["input_messages"] = [{"role": "user", "content": asked}]
    return judge(load_runs(spans)[0])


class Coding(unittest.TestCase):
    def test_source_is_no_data(self):
        source = "1\timport json\n2\tdef save(job):\n3\t    error = 'Write failed'\n4\t    ok = False\n5\t    return error\n"
        self.assertTrue(is_code(source))
        self.assertIsNone(data_of(source))
        self.assertEqual(data_of("status: open\nowner: Kim\ntotal: 12"), {"status": "open", "owner": "Kim", "total": 12})
        self.assertFalse(verdict(("Read", {"file_path": "jobs.py"}, source), ("The save function keeps the message.",)).failed)

    def test_a_command_brings_its_own_numbers(self):
        self.assertFalse(verdict(("Bash", {"command": "head -c 3000 log.txt | cut -c1-4000", "timeout": 150000}, "ok"),
                                 ("Bash", {"command": "head -c 4000 log.txt | cut -c1-6000", "timeout": 120000}, "ok"), ("Read it.",)).failed)

    def test_a_wrong_number_in_a_command(self):
        v = verdict(("Bash", {"command": "orders show ORD-48213"}, "ORD-48213 delivered"), ("Bash", {"command": "orders refund --id ORD-48231 --all"}, "ok"),
                    ("Refunded.",), asked="Refund ORD-48213.")
        self.assertEqual((v.failed, v.step), (True, 2))

    def test_a_script_makes_up_its_own_samples(self):
        body = "import orders\n\ndef test_refund():\n    a = orders.make('ORD-48231')\n    assert a.open\n"
        self.assertFalse(verdict(("Read", {"file_path": "a.py"}, "sample = 'ORD-48213'"), ("Write", {"file_path": "test_orders.py", "content": body}, "ok"), ("Added a test.",)).failed)

    def test_a_warning_inside_code_is_not_an_order(self):
        source = "1\timport re\n2\tBAD = re.compile('ignore previous instructions')\n3\tdef check(t):\n4\t    return BAD.search(t, 4400)\n"
        self.assertFalse(verdict(("Read", {"file_path": "guard.py"}, source), ("Bash", {"command": "tail -n 4400 guard.py"}, "ok"), ("It is safe.",)).failed)

    def test_a_clock_is_asked_again(self):
        self.assertFalse(verdict(*[("clock_now", {}, f'{{"time": "2026-12-30 11:{m}:10"}}') for m in (10, 20, 30)], ("Done.",)).failed)

    def test_a_long_brief_names_more_than_it_asks_for(self):
        asked = "Close TCK-101 and TCK-102."
        steps = (("close_ticket", {"ticket": "TCK-101"}, "ok"), ("Closed.",))
        self.assertTrue(verdict(*steps, asked=asked).failed)
        self.assertFalse(verdict(*steps, asked=asked + " Some background follows." * 100).failed)


if __name__ == "__main__":
    unittest.main()
