import pathlib
import sys
import unittest

sys.path[:0] = [str(pathlib.Path(__file__).resolve().parent), str(pathlib.Path(__file__).resolve().parents[1])]

from badstep.find import judge
from badstep.model import load_runs
from runs import RUNS


class Practice(unittest.TestCase):
    def test_every_run(self):
        for name, (spans, broke) in RUNS.items():
            with self.subTest(name):
                verdict = judge(load_runs(spans)[0])
                self.assertEqual(broke, verdict.step, verdict.as_dict())

    def test_quotes_are_really_in_the_run(self):
        for name, (spans, _) in RUNS.items():
            finding = judge(load_runs(spans)[0]).finding
            for at, text in finding.quotes if finding else []:
                source = [s for s in spans if at < 0 or s["step_index"] == at]
                everything = "\n".join(str(s.get(k) or "") for s in source for k in ("output_text", "tool_args", "tool_result", "status_message", "input_messages"))
                with self.subTest(name, text=text):
                    self.assertIn(text, everything)


if __name__ == "__main__":
    unittest.main()
