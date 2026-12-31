"""The working desk: compare with a healthy run, ask a person, remember the answer."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from itertools import zip_longest

from .db import TrajectDB, quoted
from .facts import key_of, leaves, stems
from .find import Verdict
from .model import Run, Step, data_of, parsed, text_of
from .rules import failed

NAME = "badstep"


@dataclass
class Split:
    good_id: str
    step: int | None          # step of the bad run where the two part ways
    bad_did: str
    good_did: str
    how: str                  # path | input | outcome | answer
    then: list = field(default_factory=list)   # what the healthy run did from there on
    good_step: int | None = None


def alike(a: Run, b: Run) -> float:
    """Shared words of the request, and shared tools."""
    wa, wb = stems(a.opening("user")), stems(b.opening("user"))
    ta, tb = {s.label for s in a.steps if s.acts}, {s.label for s in b.steps if s.acts}
    share = lambda x, y: len(x & y) / len(x | y) if x | y else 0.0
    return .5 * share(wa, wb) + .5 * share(ta, tb)


def healthy_twin(run: Run, others: list, verdicts: dict, floor: float = .35) -> Run | None:
    pool = [(alike(run, o), o) for o in others if o.trace_id != run.trace_id and o.trace_id in verdicts and not (verdicts[o.trace_id].failed or verdicts[o.trace_id].undecided)]
    best = max(pool, key=lambda p: p[0], default=(0, None))
    return best[1] if best[0] >= floor else None


def moves(run: Run, other: Run) -> list:
    """What each step did, without its wording: the tool, where every input came from, and what kind of result came back.

    Two runs for two customers never share an order number. They do share "the number the customer gave".
    When both got the very same request, the numbers themselves can be compared."""
    known, out = [("the request", (run.opening("user") + "\n" + run.opening("system")).lower())], []
    if run.opening("user") == other.opening("user"):
        known.clear()
    for s in run.steps:
        inputs = []
        if s.acts:
            doc = data_of(s.args)
            for path, x in leaves(doc) if doc is not None else [((), s.args)]:
                if key_of(path).lower() in {"timestamp", "request_id", "trace_id", "nonce", "idempotency_key"}:
                    continue
                word = text_of(x).strip().lower()
                here = re.compile(rf"(?<![\w.-]){re.escape(word)}(?![\w-])") if word else None
                inputs.append((key_of(path), next((name for name, body in known if here and here.search(body)), word)))
        out.append(((s.kind, s.label if s.acts else ""), tuple(sorted(inputs)),
                    "error" if failed(s) else "nothing" if s.acts and s.result.strip() in {"", "[]", "{}", "null"} else "something"))
        known.append((s.label, (s.result or s.output).lower()))
    return out


def local_pairs(bad: Run, good: Run):
    """Keep the matching prefix even if a later retry makes a longer match."""
    left, right = moves(bad, good), moves(good, bad)
    start = next((n for n, (a, b) in enumerate(zip(left, right)) if a != b), min(len(left), len(right)))
    yield from zip(bad.steps[:start], good.steps[:start])
    match = SequenceMatcher(None, left[start:], right[start:], autojunk=False)
    for _, i, end, j, stop in match.get_opcodes():
        yield from zip_longest(bad.steps[start + i: start + end], good.steps[start + j: start + stop])


def db_pairs(db: TrajectDB, bad: Run, good: Run):
    answer = db.post("/api/v1/query", {"query": f"DIFF TRAJECTORIES {quoted(bad.trace_id)} VS {quoted(good.trace_id)}"})
    rows = (answer.get("detail") or {}).get("diffs") or []
    order = lambda run: sorted(([run.root] if run.root else []) + run.steps, key=lambda s: (s.index, s.start_ns))
    left, right = order(bad), order(good)

    def at(steps, position):
        return steps[position] if isinstance(position, int) and 0 <= position < len(steps) else None

    for row in rows:
        a, b = at(left, row.get("step_a")), at(right, row.get("step_b"))
        if (a and a is bad.root) or (b and b is good.root):
            continue
        if a or b:
            yield a, b


def did(s: Step | None) -> str:
    if not s:
        return "nothing"
    result = " ".join(filter(None, (s.status_message, s.result, s.output if s.output != s.result else "")))
    return f"{s.label}: {s.args[:150]} -> {result[:150] or s.status}" if s.acts else f"{s.label}: {result[:300]}"


def split(db: TrajectDB | None, bad: Run, good: Run) -> Split | None:
    """The first difference in what the two runs did. The verdict never chooses it."""
    pairs = db_pairs(db, bad, good) if db is not None else local_pairs(bad, good)
    left, right = dict(zip(map(id, bad.steps), moves(bad, good))), dict(zip(map(id, good.steps), moves(good, bad)))
    for a, b in pairs:
        how = "path"
        if a and b:
            one, two = left[id(a)], right[id(b)]
            if one == two:
                continue
            if one[0] == two[0]:
                how = "input" if one[1] != two[1] else "outcome"
        # An omission is visible just before the next bad step, or at the end.
        pos = bad.steps.index(a) if a else good.steps.index(b)
        anchor = a or (bad.steps[pos] if pos < len(bad.steps) else None)
        rest = good.steps[good.steps.index(b) if b else pos:]
        return Split(good.trace_id, anchor.index if anchor else None, did(a), did(b), how, [s.label for s in rest], b.index if b else None)
    a, b = bad.last_word, good.last_word        # the same work, so only the answer can differ
    if a and b and a.speech.strip() != b.speech.strip():
        return Split(good.trace_id, a.index, did(a), did(b), "answer", [b.label], b.index)
    return None


def withdraw(db: TrajectDB, run: Run, but: str | None = None) -> None:
    """Take back the stored finding. TrajectDB tells scores apart by step too, so an older one on another step would stay."""
    mine = f"{NAME}:{run.trace_id}"
    old = {r.get("span_id") or "" for r in db.query(f"SELECT span_id FROM scores WHERE score_id = {quoted(mine)}")} - {but}
    if old:
        db.post("/api/v1/scores", {"scores": [{"score_id": mine, "trace_id": run.trace_id, "span_id": span, "name": NAME, "is_deleted": 1} for span in sorted(old)]})


def keep(db: TrajectDB, run: Run, verdict: Verdict) -> None:
    """Store the finding beside the run, one score per run, updated on every pass."""
    f = verdict.finding
    span = next((s.span_id for s in run.steps if f and s.index == f.step), "")
    withdraw(db, run, but=span)
    db.post("/api/v1/scores", {"scores": [{
        "score_id": f"{NAME}:{run.trace_id}", "trace_id": run.trace_id, "span_id": span, "name": NAME, "value": f.sure if f else 0.0,
        "label": f.kind if f else "not decided" if verdict.undecided else "healthy",
        "comment": f.say if f else verdict.note or "No step has evidence of a failure."}]})


def answer(db: TrajectDB, run: Run, verdict: Verdict, right: bool, reason: str = "", who: str = "reviewer") -> None:
    """A person confirms or rejects the finding. This is what the desk learns from."""
    f = verdict.finding
    if f is None:
        raise ValueError("this run has no finding to answer")
    span = next((s.span_id for s in run.steps if s.index == f.step), "")
    note = json.dumps({"kind": f.kind, "claim": f.say, "reason": reason}, ensure_ascii=False)
    once = hashlib.sha256(f"{run.trace_id}|{span}|{right}|{note}|{who}".encode()).hexdigest()
    db.call("/api/v1/annotations", {"trace_id": run.trace_id, "span_id": span, "name": NAME, "label": "confirmed" if right else "rejected",
                                    "score": 1.0 if right else 0.0, "comment": note, "annotator": who}, once)
    if not right:           # what a person rejected must not stay beside the run
        withdraw(db, run)


def lessons(db: TrajectDB, among: set, limit: int = 500) -> list:
    """Accusations a person rejected on these runs, newest first: (kind, claim, reason)."""
    rows = db.call(f"/api/v1/annotations?limit={limit}")
    rows = rows.get("annotations", rows.get("rows", [])) if isinstance(rows, dict) else rows
    out = []
    for r in rows:
        if r.get("name") == NAME and r.get("label") == "rejected" and r.get("trace_id") in among:
            note = parsed(r.get("comment"))
            if isinstance(note, dict) and str(note.get("reason") or "").strip():
                out.append((str(note.get("kind")), str(note.get("claim")), str(note["reason"])))
    return out


def advice(found: list, most: int = 6) -> str:
    if not found:
        return ""
    return "\n\nA person rejected these earlier accusations on other runs. Do not repeat the same misjudgement:\n" + \
        "\n".join(f"- {kind}: {claim} Rejected because: {reason}" for kind, claim, reason in found[:most])
