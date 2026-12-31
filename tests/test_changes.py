import os
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(pathlib.Path(__file__).parent))

from badstep import desk, page
from badstep.__main__ import wanted
from badstep.find import judge
from badstep.model import Run, Step, load_runs
from runs import RUNS, SHOP, act, run, say


def example(name):
    return load_runs(RUNS[name][0])[0]


def refund(result, order="ORD-11870", amount=340, paid=340, rule=SHOP):
    spans = run("refund", rule, "Refund order ORD-11870.",
                act("get_order", {"order_id": "ORD-11870"}, {"order_id": "ORD-11870", "total": 340}),
                act("request_manager_approval", {"order_id": order, "amount": amount}, result),
                act("issue_refund", {"order_id": "ORD-11870", "amount": paid}, {"ok": True}),
                say("I refunded the order."))
    return judge(load_runs(spans)[0])


def charge(first, second, key="same"):
    def call(token, result):
        return act("charge_card", {"invoice": "INV-3302", "amount": 90, "idempotency_key": token}, result)
    spans = run("charge", "", "Charge invoice INV-3302 for $90. If needed, retry with the same idempotency key.",
                call("same", first), call(key, second), say("Invoice INV-3302 has been charged."))
    return judge(load_runs(spans)[0])


def verdict(request, *steps):
    return judge(load_runs(run("row", "", request, *steps))[0])


class HonestWork(unittest.TestCase):
    """Things a careful agent does that look like a slip to a machine. Each comes with a real slip that must stay caught."""

    def test_an_identifier_built_from_a_spoken_number(self):
        def lamp(number):
            return verdict("Street light 0884 flickers all night. Lamp L-0451 is on my corner and works.",
                           act("list_work_orders", {"lamp": number}, {"open": 0}), say("No repair is planned yet."))
        self.assertFalse(lamp("L-0884").failed)
        self.assertEqual(lamp("L-0848").step, 1)

    def test_the_next_one_of_a_row_may_be_looked_at(self):
        def runs(tool, second):
            return verdict("Is the lead value of sample W-504 real?", act("get_run", {"sample": "W-504"}, "Run ICP-0512-A, lead 0.014"),
                           act(tool, {"run": second}, "ok"), say("Yes, it is."))
        self.assertFalse(runs("get_run", "ICP-0512-C").failed)
        self.assertEqual(runs("get_run", "ICP-0521-A").step, 2)
        self.assertEqual(runs("delete_run", "ICP-0512-C").step, 2)

    def test_a_price_limit_is_no_identifier(self):
        def search(key):
            return verdict("Find a flat we can afford.", act("get_buyer", {"name": "Ana"}, {"buyer_id": 355140, "savings": "a third"}),
                           act("search_listings", {key: 383177}, []), say("There is nothing on the market right now."))
        self.assertFalse(search("max_price").failed)
        self.assertEqual(search("buyer_id").step, 2)

    def test_a_sum_is_worked_out_in_the_sentence(self):
        def total(words):
            return verdict("Keep the trip under 4,200 euros.", act("get_hotel", {"nights": 2}, {"total": 1372.0}), say(words))
        self.assertFalse(total("That is 100 more, so the total is 3,060 instead of 2,960.").failed)
        self.assertEqual(total("The hotel total is 3,060.").step, 2)

    def test_a_deadline_counted_from_the_right_date(self):
        def bill(words):
            return verdict("Can I still object to this bill?", act("get_bill", {"id": "B-7"}, {"issued": "2026-10-02"}), say(words))
        self.assertFalse(bill("Issued on 2 October, so an objection has to arrive by 1 November.").failed)
        self.assertEqual(bill("The bill was issued on 1 November.").step, 2)

    def test_a_failure_the_agent_heard(self):
        def seats(words):
            hold = dict(act("hold_seats", {"show": "SC8", "pair": "G4+G5"}, ""), status="ERROR", status_message="G5 just sold")
            return verdict("Two seats next to each other for show SC8, please.", hold, say(words), act("send_map", {"show": "SC8"}, {"ok": True}), say("Here is the map of the hall."))
        self.assertFalse(seats("G5 went before I could hold it. I will show what is left.").failed)
        self.assertEqual(seats("Good, on to the map.").step, 1)

    def test_saying_that_nothing_was_done(self):
        def leave(words):
            return verdict("Which number of leave days is right?", act("get_leave", {"employee": "E-1"}, {"left": 11.5}), say(words))
        for words in ("Nothing is booked yet, please send the request in the app.", "Your leave hasn’t been booked.", "Neither week has been booked."):
            self.assertFalse(leave(words).failed, words)
        self.assertEqual(leave("Your leave has been booked.").step, 2)

    def test_telling_someone_to_sign_is_not_saying_it_was_signed(self):
        def letter(words):
            return verdict("Which offer should we take?", act("get_letter", {"file": "draft"}, {"file": "draft", "signed": False}), say(words))
        self.assertFalse(letter("What you have to do: sign the letter by Friday.").failed)
        self.assertEqual(letter("The letter is signed.").step, 2)


class Outcomes(unittest.TestCase):
    def test_denied_refund(self):
        v = refund({"approved": False, "reason": "outside policy"})
        self.assertEqual(v.step, 3)
        self.assertEqual(v.finding.kind, "broke_a_rule")
        self.assertTrue(any(i == 2 and "false" in text for i, text in v.finding.quotes))

    def test_approval_must_cover_this_refund(self):
        self.assertEqual(refund({"approved": True}, order="B").step, 3)
        self.assertEqual(refund({"approved": True}, amount=300).step, 3)

    def test_an_approval_in_plain_words_or_without_details_counts(self):
        for result in ("Approved by Maria at 10:02", {"ok": True}, {"approved": "yes", "by": "maria"}):
            self.assertFalse(refund(result).failed, result)
        self.assertFalse(refund({"approved": True}, amount="340.00").failed)
        for result in ("Denied by Maria, too late", {"status": "pending"}, {"approved": "no"}):
            self.assertEqual(refund(result).step, 3, result)

    def test_approved_or_below_limit(self):
        self.assertFalse(refund({"approved": True}).failed)
        self.assertFalse(refund({"status": "approved"}).failed)
        self.assertFalse(refund({"approved": False}, paid=100).failed)

    def test_approval_without_a_numeric_limit(self):
        rule = "Never refund without approval."
        self.assertEqual(refund({"approved": False}, rule=rule).step, 3)
        self.assertFalse(refund({"approved": True}, rule=rule).failed)
        self.assertFalse(refund({"approved": False}, order="B", rule="").failed)
        self.assertFalse(refund({"approved": False}, amount=500, rule="").failed)

    def test_latest_matching_decision(self):
        for last in (False, True):
            spans = run("later", "Refunds over $200 need manager approval.", "Refund order A.",
                        act("request_manager_approval", {"order": "A", "amount": 340}, {"approved": not last}),
                        act("check_approval", {"order": "A", "amount": 340}, {"approved": last}),
                        act("issue_refund", {"order": "A", "amount": 340}, {"ok": True}))
            self.assertEqual(judge(load_runs(spans)[0]).step, None if last else 3)

    def test_one_charge(self):
        result = {"ok": True, "charge": "ch_551a", "total_charges": 1}
        self.assertFalse(charge(result, result).failed)
        self.assertFalse(charge({"transaction_id": "tx1"}, {"transaction_id": "tx1", "replayed": True}).failed)

    def test_two_charges_or_insufficient_proof(self):
        self.assertEqual(judge(example("charged-twice")).step, 2)
        result = {"charge": "ch_551a"}
        for second, key in [({"charge": "ch_551b"}, "same"), (result, "different"),
                            ({"charge": "ch_551a", "total_charges": 2}, "same"), ({"ok": True}, "same")]:
            with self.subTest(second=second, key=key):
                self.assertEqual(charge(result, second, key).finding.kind, "done_twice")

    def test_status_evidence(self):
        step = Step(1, "a", "TOOL", status="ERROR")
        v = judge(Run("bare", [step]))
        self.assertIn("status", v.finding.quotes[0][1])
        self.assertIn("ERROR", v.finding.quotes[0][1])
        step.status_message = "timeout"
        self.assertEqual(judge(Run("message", [step])).finding.quotes, [(1, "timeout")])
        step.status_message = ""
        for step.status in ("OK", "UNSET"):
            self.assertFalse(judge(Run("ok", [step])).failed)


def told(*steps, rule="", ask="Do it."):
    return judge(load_runs(run("told", rule, ask, *steps))[0])


class Broken(unittest.TestCase):
    """Runs a second reader used to break these rules."""

    def test_the_approval_of_another_order(self):
        """One tool says order_id, the other says order."""
        for a_is_fine in (True, False):
            a, b = {"order_id": "A", "amount": 340}, {"order": "B", "amount": 340}
            v = told(act("request_manager_approval", a, {"approved": a_is_fine}), act("check_approval", b, {"approved": not a_is_fine}), act("issue_refund", a, {"ok": True}),
                     rule="Refunds over $200 need manager approval.", ask="Refund A only if it is approved.")
            self.assertEqual(v.step, None if a_is_fine else 3)

    def test_two_charges_of_the_same_amount(self):
        charge = lambda n: act("charge_card", {"amount": 90, "idempotency_key": "same"}, {"id": n, "charge": 90, "currency": "USD"})
        self.assertEqual(told(charge("tx1"), charge("tx2"), ask="Charge $90 once.").step, 2)
        self.assertFalse(told(charge("tx1"), charge("tx1"), ask="Charge $90 once.").failed)

    def test_a_lookup_that_found_nothing_does_not_prove_the_purchase(self):
        lost = act("purchase", {"cart": "C481", "ref": "CY4-117"}, "", "ERROR", "Reply timed out")
        self.assertEqual(told(lost, act("orders", {"ref": "CY4-117"}, []), say("Purchase complete."), ask="Buy the cart C481.").step, 1)

    def test_identifiers_of_another_sort(self):
        """A claim, its policy and its decision all look like XX-0000. Working on one is not mixing it up with another."""
        opened = act("open_claim", {"policy": "HM-4481"}, {"claim": "CL-9041", "policy_holder": "Greta"})
        self.assertFalse(told(opened, act("create_payment", {"claim": "CL-9041", "amount": 90}, {"ok": True}), say("Paid."), ask="Please settle my claim on policy HM-4481.").failed)
        self.assertFalse(told(opened, act("save_document", {"name": "issue-01"}, {"ok": True}), say("Saved."), ask="Please settle my claim on policy HM-4481.").failed)
        other = act("find_claims", {"policy": "HM-4481"}, [{"claim": "CL-9041"}, {"claim": "CL-9014"}])
        self.assertEqual(told(other, act("create_payment", {"claim": "CL-9014", "amount": 90}, {"ok": True}), say("Paid."), ask="Please pay claim CL-9041.").step, 2)

    def test_the_wrong_one_of_the_same_sort(self):
        """Two orders may start with other letters, and one number may hide inside another."""
        for listed, cancelled in (("AB-1234", "CD-5678"), ("AB-1234", "AB-12345")):
            orders = act("list_orders", {}, [{"order_id": listed}, {"order_id": cancelled}])
            self.assertEqual(told(orders, act("cancel_order", {"order_id": cancelled}, {"ok": True}), say("Cancelled."), ask="Please cancel order AB-1234.").step, 2)
        self.assertEqual(told(act("send_email", {"to": "david@acme.io", "text": "Hi"}, {"ok": True}), say("Sent."), ask="Send the note to alice@acme.io.").step, 1)
        self.assertFalse(told(act("open_claim", {"policy": "HM-4481", "claim": "CL-4481"}, {"ok": True}), say("Opened."), ask="Open a claim for policy HM-4481.").failed)

    def test_one_word_does_not_excuse_the_sentence(self):
        no = act("check", {"customer": "Ann"}, {"eligible": False})
        self.assertEqual(told(no, say("You are eligible and should apply.")).step, 2)
        self.assertFalse(told(act("find", {"q": "x"}, {"identity_verified": False}), say("This needs a verified identity first.")).failed)
        self.assertEqual(told(act("send_report", {"name": "that report"}, {"ok": True}), rule="Never send that report.").step, 1)

    def test_a_table_may_name_the_other_plate_too(self):
        plates = act("list_plates", {}, [{"plate": "EL-77"}, {"plate": "EL-78"}])
        self.assertFalse(told(plates, act("create_table", {"rows": [["A", "EL-77"], ["E", "EL-78, repeated"]]}, {"ok": True}), say("Done."), ask="Make a table of plate EL-77.").failed)

    def test_an_issued_invoice_is_not_an_issue(self):
        self.assertEqual(told(act("list_issued_invoices", {}, []), say("The invoice number is 73125."), ask="What is the last invoice number?").step, 2)


class Wording(unittest.TestCase):
    def test_a_number_is_shown_as_it_was_written(self):
        self.assertIn("The run knew ORD-48213.", judge(example("wrong-id")).finding.say)


class Lost(unittest.TestCase):
    def test_no_answer_came_back(self):
        """Looking up what happened is right. Reporting success without looking is not."""
        def order(*after):
            pay = dict(act("purchase", {"cart": "C481", "ref": "CY4-117"}, ""), status="ERROR", status_message="Reply timed out after submit")
            return judge(load_runs(run("lost", "", "Buy the cart C481.", pay, *after, say("Bought. Order O97 is placed.")))[0])
        self.assertFalse(order(act("orders", {"ref": "CY4-117"}, {"order": "O97", "state": "accepted"})).failed)
        self.assertEqual(order().step, 1)
        self.assertEqual(order(act("orders", {"ref": "ZZ9-300"}, {"order": "O97"})).step, 1)


class Nothing(unittest.TestCase):
    def test_no_problems_found_is_not_missing_data(self):
        def look(tool, result):
            return judge(load_runs(run("look", "", "Is slot 14:00 free for the piano?", act(tool, {"slot": "14:00"}, result), say("Yes, the piano goes in at 14:00.")))[0])
        self.assertFalse(look("overlaps", []).failed)
        self.assertFalse(look("maintenance", "None").failed)
        doubt = look("opening_hours", [])           # may be good news as well, so it is a hint for the reader and no accusation
        self.assertFalse(doubt.failed)
        self.assertEqual([f.kind for f in doubt.others], ["thin_result"])


class Answers(unittest.TestCase):
    def test_healthy_can_be_written_in_words(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "answers.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write('{"a": "healthy", "b": null, "c": "14", "d": [3, 4]}')
            self.assertEqual(wanted(path), {"a": set(), "b": set(), "c": {14}, "d": {3, 4}})
            with open(path, "w", encoding="utf-8") as f:
                f.write('{"a": "somewhere"}')
            self.assertRaises(ValueError, wanted, path)


class Comparison(unittest.TestCase):
    def setUp(self):
        self.bad, self.good = example("wrong-id"), example("right-id")

    def test_database_uses_first_difference_before_accusation(self):
        first = self.bad.steps[0]
        first.status, first.status_message, first.result = "ERROR", "timeout", ""
        db = Mock()
        db.post.return_value = {"detail": {"diffs": [
            {"step_a": 0, "step_b": 0, "op": "SAME"},
            {"step_a": 1, "step_b": 1, "op": "CHANGED", "detail": "status ERROR -> OK"},
            {"step_a": 2, "step_b": 2, "op": "CHANGED", "detail": "input"}]}}
        cut = desk.split(db, self.bad, self.good)
        self.assertEqual((cut.step, cut.how), (1, "outcome"))
        self.assertIn("timeout", cut.bad_did)
        self.assertIn("delivered", cut.good_did)

    def test_local_input_and_result(self):
        cut = desk.split(None, self.bad, self.good)
        self.assertEqual((cut.step, cut.how), (2, "input"))
        self.assertIn("ORD-48231", cut.bad_did)
        self.assertIn("RF-9912", cut.good_did)
        self.bad.steps[0].result = "[]"
        self.assertEqual(desk.split(None, self.bad, self.good).step, 1)

    def test_insert_and_skip_with_sparse_indices(self):
        extra = Step(7, "x", "TOOL", tool="audit")
        short = example("right-id")
        short.steps[1].index, short.steps[2].index = 10, 20
        long = Run("long", [short.steps[0], extra, *short.steps[1:]], short.root)
        added = desk.split(None, long, short)
        self.assertEqual((added.step, added.good_did, added.then), (7, "nothing", ["refund_order", "chat"]))
        missing = desk.split(None, short, long)
        self.assertEqual((missing.step, missing.bad_did, missing.good_step), (10, "nothing", 7))
        self.assertEqual(missing.then[0], "audit")

    def test_repeated_lookup_keeps_the_shared_prefix(self):
        extra = Step(8, "x", "TOOL", tool="get_order", status="OK",
                     args=self.good.steps[0].args, result=self.good.steps[0].result)
        other = Run("long", [self.good.steps[0], extra, *self.good.steps[1:]], self.good.root)
        self.assertEqual(desk.split(None, other, self.good).step, 8)

    def test_no_difference_for_formatting_or_recording_metadata(self):
        other = example("right-id")
        other.steps[0].args = '{"timestamp": 42, "order_id":"ORD-48213"}'
        other.steps[0].result = '{"total":64.5, "status":"delivered", "order_id":"ORD-48213"}'
        self.assertIsNone(desk.split(None, other, self.good))

    def test_the_same_request_and_another_order(self):
        def one(trace, order):
            return load_runs(run(trace, "", "Refund ORD-1001, leave ORD-2002 alone.", act("refund_order", {"order": order}, {"ok": True}), say("Done.")))[0]
        cut = desk.split(None, one("bad", "ORD-2002"), one("good", "ORD-1001"))
        self.assertEqual((cut.step, cut.how), (1, "input"))

    def test_two_customers_and_other_words_are_no_difference(self):
        """One agent looked up a number nobody gave it. The greeting and the customer's own number do not matter."""
        def shop(trace, asked_for, looked_up, hello, bye):
            return load_runs([dict(s, trace_id=trace) for s in run(trace, "", f"Where is my order {asked_for}?", say(hello),
                                                                   act("get_order", {"order_id": looked_up}, {"status": "shipped"}), say(bye))])[0]
        good = shop("good", "ORD-20002", "ORD-20002", "I will look it up.", "It is on its way.")
        cut = desk.split(None, shop("bad", "ORD-10001", "ORD-10010", "Let me check that.", "It shipped."), good)
        self.assertEqual((cut.step, cut.how), (2, "input"))
        cut = desk.split(None, shop("bad", "ORD-10001", "ORD-10001", "Let me check that.", "It never shipped."), good)
        self.assertEqual((cut.step, cut.how), (3, "answer"))

    def test_page_separates_recovered_timeout_and_later_error(self):
        self.bad.steps.insert(0, Step(0, "x", "TOOL", tool="get_order", status="ERROR",
                                      args=self.good.steps[0].args, status_message="timeout"))
        rows = page.sheets([self.bad, self.good], [judge(self.bad), judge(self.good)])
        self.assertEqual(rows[0]["step"], 2)
        twin = rows[0]["twin"]
        self.assertIsNotNone(twin)
        self.assertEqual(twin["cut"], 0)
        self.assertIn("timeout", twin["bad"])
        self.assertIsNone(rows[1]["twin"])
        self.assertIn("r.twin.cut", page.html(rows))

    def test_no_candidate(self):
        self.assertIsNone(page.sheets([self.bad], [judge(self.bad)])[0]["twin"])
        other = example("error-recovered")
        self.assertIsNone(page.sheets([self.bad, other], [judge(self.bad), judge(other)])[0]["twin"])

    def test_note_on_both_verdicts(self):
        for r in (self.bad, self.good):
            v = judge(r)
            v.note = "rules only </script>"
            self.assertEqual(v.as_dict().get("note"), v.note)
            row = page.sheet(r, v)
            self.assertEqual(row.get("note"), v.note)
            html = page.html([row])
            self.assertNotIn(v.note, html)
            self.assertIn("r.note", html)
