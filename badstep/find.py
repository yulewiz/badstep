"""Turns the checks into one answer: a step, or silence."""

from __future__ import annotations

from dataclasses import dataclass, field

from .model import Run
from .rules import CHECKS, Finding, View, changes_things, failed, lost_in_handoff

SURE_ENOUGH = 0.6


@dataclass
class Verdict:
    trace_id: str
    failed: bool
    step: int | None = None
    finding: Finding | None = None
    others: list = field(default_factory=list)
    note: str = ""

    @property
    def undecided(self) -> bool:
        """Nothing was proven, and something kept us from calling the run healthy."""
        return not self.failed and bool(self.note)

    @property
    def remarks(self) -> list:
        """True as far as they go, but too small to call the run failed."""
        return [] if self.failed else [f for f in self.others if f.weight is not None]

    def as_dict(self) -> dict:
        f = self.finding
        return {"trace_id": self.trace_id, "failed": self.failed, "step": self.step, "undecided": self.undecided, "note": self.note,
                "kind": f.kind if f else None, "confidence": round(f.sure, 2) if f else None, "why": f.say if f else "Nothing could be proven." if self.undecided else "No step has evidence of a failure.",
                "evidence": [{"step": i, "text": t} for i, t in f.quotes] if f else [], "weight": f.weight if f else None,
                "also_seen": [{"step": o.step, "kind": o.kind, "confidence": round(o.sure, 2), "why": o.say, **({"weight": o.weight} if o.weight is not None else {})} for o in self.others]}


def put_right(view: View, f: Finding) -> bool:
    """The run noticed the slip itself and nothing wrong reached the end."""
    if not f.wrong or not f.right or f.kind == "lost_in_handoff":
        return False
    later = [s for s in view.steps if s.index > f.step]
    slip = next((s for s in view.steps if s.index == f.step), None)
    if slip and changes_things(slip) and not failed(slip):
        return False        # the wrong record was really changed, looking up the right one repairs nothing
    wrong, right = f.wrong.lower(), f.right.lower()
    said_right = any(right in (s.args + s.output).lower() for s in later)
    return said_right and wrong not in view.ending.lower() and right in "\n".join(s.args + s.output for s in later).lower() and \
        any(right in s.args.lower() for s in later if s.acts) and f.kind in {"wrong_argument", "misread_result"}


def judge(run: Run, threshold: float = SURE_ENOUGH, blame: str = "tool") -> Verdict:
    view = View(run)
    found = [f for check in CHECKS for f in check(view)]
    found = [f for f in found if not put_right(view, f)]
    found += lost_in_handoff(view, found)
    if blame == "decision":
        for f in found:
            if f.kind == "error_ignored":
                f.step = f.quotes[-1][0]
    solid = sorted((f for f in found if f.sure >= threshold), key=lambda f: (f.step, -f.sure))
    if not solid:
        return Verdict(run.trace_id, False, others=sorted(found, key=lambda f: -f.sure)[:3])
    top = max(f.sure for f in solid)
    root = next(f for f in solid if f.sure >= top - 0.1)
    rest, told = [], {(root.step, root.kind)}
    for f in solid:
        if (f.step, f.kind) not in told:
            told.add((f.step, f.kind))
            rest.append(f)
    return Verdict(run.trace_id, True, root.step, root, rest[:4])
