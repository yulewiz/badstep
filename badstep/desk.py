"""The working desk: compare with a healthy run, ask a person, remember the answer."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

from .db import TrajectDB, quoted
from .facts import stems
from .find import Verdict
from .model import Run, parsed

NAME = "badstep"


@dataclass
class Split:
    good_id: str
    step: int | None          # step of the bad run where the two part ways
    bad_did: str
    good_did: str
    how: str                  # path | outcome | input
    then: list = field(default_factory=list)   # what the healthy run did from there on


def alike(a: Run, b: Run) -> float:
    """Shared words of the request, and shared tools."""
    wa, wb = stems(a.opening("user")), stems(b.opening("user"))
    ta, tb = {s.label for s in a.steps if s.acts}, {s.label for s in b.steps if s.acts}
    share = lambda x, y: len(x & y) / len(x | y) if x | y else 0.0
    return .5 * share(wa, wb) + .5 * share(ta, tb)


def healthy_twin(run: Run, others: list, verdicts: dict, floor: float = .35) -> Run | None:
    pool = [(alike(run, o), o) for o in others if o.trace_id != run.trace_id and o.trace_id in verdicts and not verdicts[o.trace_id].failed]
    best = max(pool, key=lambda p: p[0], default=(0, None))
    return best[1] if best[0] >= floor else None


def split(db: TrajectDB, bad: Run, good: Run, accused: int | None = None) -> Split | None:
    """TrajectDB lines the two runs up; we read off where they stop agreeing."""
    answer = db.post("/api/v1/query", {"query": f"DIFF TRAJECTORIES {quoted(bad.trace_id)} VS {quoted(good.trace_id)}"})
    rows = (answer.get("detail") or {}).get("diffs") or []
    order = lambda run: sorted(([run.root] if run.root else []) + run.steps, key=lambda s: (s.index, s.start_ns))
    left, right = order(bad), order(good)

    def at(steps, position):
        return steps[position] if isinstance(position, int) and 0 <= position < len(steps) else None

    def did(step):
        return f"{step.label}: {step.args or step.output or step.result}" if step else "nothing"

    found = {}
    for row in rows:
        a, b = at(left, row.get("step_a")), at(right, row.get("step_b"))
        if a is bad.root or b is good.root:
            continue
        op, detail = row.get("op"), str(row.get("detail"))
        if op not in {"SAME", "CHANGED"}:
            found.setdefault("path", (a, b))
        elif op == "CHANGED" and " -> " in detail and detail.split("status ")[-1].split(",")[0].split(" -> ")[0] != detail.split(" -> ")[-1].split(",")[0]:
            found.setdefault("outcome", (a, b))
        if a is not None and a.index == accused:
            found.setdefault("input", (a, b))
    for how in ("input", "path", "outcome"):
        if how in found and any(found[how]):
            a, b = found[how]
            one, two = did(a), did(b)
            if one == two:      # the same act, so the difference is what came back
                one, two = (f"{x[:120]} -> {s.result or s.status_message or 'nothing'}" for x, s in ((one, a), (two, b)))
            if one != two:
                rest = right[right.index(b):] if b in right else []
                return Split(good.trace_id, a.index if a else None, one[:320], two[:320], how, [s.label for s in rest])
    return None


def keep(db: TrajectDB, run: Run, verdict: Verdict) -> None:
    """Store the finding beside the run, one score per run, updated on every pass."""
    f = verdict.finding
    span = next((s.span_id for s in run.steps if f and s.index == f.step), "")
    db.post("/api/v1/scores", {"scores": [{
        "score_id": f"{NAME}:{run.trace_id}", "trace_id": run.trace_id, "span_id": span, "name": NAME, "value": f.sure if f else 0.0,
        "label": f.kind if f else "healthy", "comment": f.say if f else "No step has evidence of a failure."}]})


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
