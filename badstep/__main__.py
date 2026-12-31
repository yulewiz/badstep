"""Command line: find, show, compare, review, page, serve, score. Reads a TrajectDB server or a JSON file."""

from __future__ import annotations

import argparse
import json
import os
import sys

from . import __version__, desk, page, trace
from .db import TrajectDB
from .find import SURE_ENOUGH, judge
from .model import load_runs
from .reader import WEIGHT, Model, read_all


def runs_of(args) -> list:
    if args.file:
        found = [args.file]
        if os.path.isdir(args.file):
            found = sorted(os.path.join(args.file, n) for n in os.listdir(args.file) if n.endswith((".json", ".jsonl")))
        runs = []
        for path in found:
            with open(path, encoding="utf-8-sig", errors="replace") as f:
                runs += load_runs(f.read())
        if not runs:
            raise ValueError(f"no recorded steps found in {args.file}")
        return runs
    runs = server(args).runs(args.project)
    if not runs:                # an empty answer looks like a healthy one, so say what is missing
        there = server(args).projects() if args.project else []
        raise ValueError(f"project {args.project!r} has no runs. Projects with runs: {', '.join(there)}" if there else f"TrajectDB at {args.db} holds no runs yet. Put some in with: python -m badstep load demo/runs.json")
    return runs


def server(args) -> TrajectDB:
    return TrajectDB(args.db, os.environ.get("TRAJECTDB_API_KEY", ""))


def progress(done: int, all: int) -> None:
    print(f"\r{done} of {all} runs read", end="\n" if done == all else "", file=sys.stderr, flush=True)


def judged(args, runs: list) -> list:
    model = None if args.rules_only else Model.from_env()
    if model is None:
        if not args.rules_only:
            print("badstep: no model is set (BADSTEP_MODEL or BADSTEP_COMMAND), using the rules alone", file=sys.stderr)
        return [judge(r, args.sure, args.blame) for r in runs]
    learned = ""
    if not args.file:           # what a person taught it on any run of this project. Without a project, only on the runs at hand
        db = server(args)
        learned = desk.advice(desk.lessons(db, set(db.trace_ids(args.project)) if args.project else {r.trace_id for r in runs}))
    verdicts = read_all(runs, model, workers=args.workers, blame=args.blame, threshold=args.sure, learned=learned, weight=args.weight, told=progress if len(runs) > 1 else None)
    trace.flush()
    return verdicts


def spoken(verdict) -> str:
    if not verdict.failed:
        return f"{verdict.trace_id}  " + (f"not decided  ({verdict.note})" if verdict.undecided else "healthy") + "".join(f"\n  small remark on step {f.step}, weight {f.weight} of 10: {f.say}" for f in verdict.remarks)
    f = verdict.finding
    lines = [f"{verdict.trace_id}  step {f.step}  {f.kind}  {f.sure:.2f}", f"  {f.say}"]
    lines += [f"  step {i}: {t[:200]!r}" if i >= 0 else f"  request: {t[:200]!r}" for i, t in f.quotes]
    return "\n".join(lines + ([f"  ({verdict.note})"] if verdict.note else []))


def one(runs: list, trace_id: str):
    hits = [r for r in runs if r.trace_id.startswith(trace_id)]
    if len(hits) != 1:
        raise ValueError(f"{len(hits)} runs start with {trace_id!r}")
    return hits[0]


def find(args) -> None:
    runs = [r for r in runs_of(args) if not args.trace or r.trace_id.startswith(args.trace)]
    if not runs:
        raise ValueError(f"no run starts with {args.trace!r}")
    verdicts = judged(args, runs)
    if args.write_back and not args.file:
        for r, v in zip(runs, verdicts):
            desk.keep(server(args), r, v)
    if args.json:
        print(json.dumps([v.as_dict() for v in verdicts], ensure_ascii=False, indent=2))
    else:
        print("\n\n".join(spoken(v) for v in verdicts))
        print(f"\n{len(verdicts)} runs, {sum(v.failed for v in verdicts)} with a failure" + waiting(verdicts))


def waiting(verdicts: list) -> str:
    left = sum(v.undecided for v in verdicts)
    return f", {left} not decided" if left else ""


def load(args) -> None:
    """Puts recorded spans into TrajectDB, for a first look at an empty server."""
    with open(args.spans, encoding="utf-8") as f:
        doc = json.load(f)
    spans = doc.get("spans") if isinstance(doc, dict) else doc
    if not isinstance(spans, list) or not all(isinstance(s, dict) and s.get("trace_id") and s.get("span_id") for s in spans) or not spans:
        raise ValueError(f"{args.spans} holds no TrajectDB spans, a list under \"spans\" is needed")
    server(args).load([{**s, "project_id": args.project} for s in spans] if args.project else spans)
    print(f"{len({s['trace_id'] for s in spans})} runs are in TrajectDB now")


def show(args) -> None:
    run = one(runs_of(args), args.trace)
    verdict = judged(args, [run])[0]
    bad = verdict.step
    print(f"REQUEST  {run.opening('user')[:600]}\n")
    for s in run.steps:
        mark = ">>" if s.index == bad else "  "
        print(f"{mark} {s.index:>3}  {s.kind:<8} {s.label[:28]:<28} {(s.args or s.output)[:90]!r}" + (f" -> {s.result[:90]!r}" if s.result else ""))
    print("\n" + spoken(verdict))


def compare(args) -> None:
    runs = runs_of(args)
    bad = one(runs, args.trace)
    verdicts = {r.trace_id: v for r, v in zip(runs, judged(args, runs))}
    good = one(runs, args.good) if args.good else desk.healthy_twin(bad, runs, verdicts)
    if good is None:
        print("No healthy run is close enough to compare with.")
        return
    cut = desk.split(None if args.file else server(args), bad, good)
    print(spoken(verdicts[bad.trace_id]) + f"\n\nhealthy run  {good.trace_id}")
    if cut:
        where = "at the end" if cut.step is None else f"{'before' if cut.bad_did == 'nothing' else 'at'} step {cut.step}"
        print(f"they part {where} ({cut.how})\n  bad:  {cut.bad_did}\n  good: {cut.good_did}")
    else:
        print("Both runs did the same things and gave the same answer.")


def review(args) -> None:
    """Every finding waits for a person before it is stored as confirmed."""
    if args.file:
        raise ValueError("review needs a TrajectDB server, answers are stored there")
    db, runs = server(args), runs_of(args)
    for run, verdict in zip(runs, judged(args, runs)):
        if not verdict.failed:
            continue
        print("\n" + spoken(verdict))
        said = input("  right? [y]es, [n]o, [s]kip, [q]uit: ").strip().lower()[:1]
        if said == "q":
            break
        if said in ("y", "n"):
            reason = input("  why not? ").strip() if said == "n" else ""
            if said == "y":
                desk.keep(db, run, verdict)
            desk.answer(db, run, verdict, said == "y", reason)


def report(args) -> None:
    runs = runs_of(args)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(page.html(page.sheets(runs, judged(args, runs), None if args.file else server(args))))
    print(f"wrote {args.out}")


def serve(args) -> None:
    if args.file:
        raise ValueError("serve needs a TrajectDB server, answers are stored there")
    runs = runs_of(args)
    page.serve(runs, judged(args, runs), server(args), args.port)


def wanted(path: str) -> dict:
    """Answers: {run id: step}, a list of steps when several are right, null or "healthy" for a healthy run."""
    def once(pairs):
        if len({k for k, _ in pairs}) != len(pairs):
            raise ValueError("the answers name a run twice")
        return dict(pairs)

    with open(path, encoding="utf-8") as f:
        said = json.load(f, object_pairs_hook=once)
    if isinstance(said, list):
        said = once([(a["trace_id"], a) for a in said])
    out = {}
    for k, v in said.items():
        if isinstance(v, dict):
            v = None if v.get("failed") is False else v["steps"] if v.get("steps") else [v.get("step"), *(v.get("also_ok") or [])]
        if isinstance(v, str):
            v = None if v.strip().lower() in {"healthy", "ok", "good", "pass", "passed", "success", "none", "null", "no failure"} else int(v) if v.strip().isdigit() else v
        steps = [] if v is None else v if isinstance(v, list) else [v]
        if any(isinstance(x, bool) or not isinstance(x, int) for x in steps) or v == []:
            raise ValueError(f"the answer for {k} is not a step number: {v!r}")
        out[k] = set(steps)
    return out


def score(args) -> None:
    """Measures the verdicts against known answers."""
    answers = wanted(args.answers)
    runs = [r for r in runs_of(args) if r.trace_id in answers]
    if len(runs) != len(answers):
        lost = sorted(set(answers) - {r.trace_id for r in runs})
        raise ValueError(f"{len(lost)} answers belong to no run: {', '.join(lost[:5])}")
    verdicts = judged(args, runs)
    broken = [(v, answers[v.trace_id]) for v in verdicts if answers[v.trace_id]]
    healthy = [v for v in verdicts if not answers[v.trace_id]]
    sums = {"runs": len(runs), "failures": len(broken), "found": sum(v.failed for v, _ in broken), "exact step": sum(v.failed and v.step in w for v, w in broken),
            "healthy": len(healthy), "false alarms": sum(v.failed for v in healthy), "not decided": sum(v.undecided for v in verdicts)}
    with trace.span("badstep.score", "CHAIN", input=f"{len(runs)} runs with known answers") as whole:
        for v in verdicts:
            want = answers[v.trace_id]
            right = v.failed and v.step in want if want else not v.failed and not v.undecided
            with trace.span("known answer", "EVALUATOR", input={"run": v.trace_id, "answer": sorted(want) or "healthy"}, badstep__run=v.trace_id,
                            output={"said": v.step if v.failed else "not decided" if v.undecided else "healthy", "right": right}, badstep__score=1.0 if right else 0.0):
                pass
            if not right:
                print(f"{v.trace_id}  answer {sorted(want) or 'healthy'}, said {v.step if v.failed else 'nothing for sure' if v.undecided else 'healthy'}" + (f"\n  {v.finding.say}" if v.failed else ""))
        whole.note(output=sums)
    print(f"\nfound {sums['found']} of {sums['failures']} failures, exact step {sums['exact step']}, false alarms {sums['false alarms']} of {sums['healthy']} healthy runs" + waiting(verdicts))


def main(argv: list | None = None) -> int:
    p = argparse.ArgumentParser(prog="badstep", description="Finds the step where an agent run went wrong.")
    p.add_argument("--version", action="version", version=__version__)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--db", default=os.environ.get("TRAJECTDB_URL", "http://127.0.0.1:4318"), help="TrajectDB address")
    common.add_argument("--file", help="read a recording from a file, or every recording in a folder, instead of a server")
    common.add_argument("--project")
    common.add_argument("--rules-only", action="store_true", help="do not ask a model")
    common.add_argument("--sure", type=float, default=SURE_ENOUGH, help="stay silent below this confidence")
    common.add_argument("--weight", type=int, choices=range(11), default=WEIGHT, metavar="0-10", help="how much a mistake must matter to call the run failed. 0 reports every proven mistake")
    common.add_argument("--blame", choices=("tool", "decision"), default="tool", help="when a tool fails and is ignored: blame the tool step or the next decision")
    common.add_argument("--workers", type=int, default=4)
    common.add_argument("--no-tracing", action="store_true", help="send nothing to Future AGI even when its keys are set")
    sub = p.add_subparsers(dest="do", required=True)
    f = sub.add_parser("find", parents=[common], help="judge every run")
    f.add_argument("--trace", help="only runs whose id starts with this")
    f.add_argument("--json", action="store_true")
    f.add_argument("--write-back", action="store_true", help="store the findings in TrajectDB as scores")
    n = sub.add_parser("load", help="put recorded spans from a file into TrajectDB")
    n.add_argument("spans", help="JSON file with TrajectDB spans, such as demo/runs.json")
    n.add_argument("--db", default=os.environ.get("TRAJECTDB_URL", "http://127.0.0.1:4318"), help="TrajectDB address")
    n.add_argument("--project")
    n.set_defaults(no_tracing=True)
    s = sub.add_parser("show", parents=[common], help="print one run with the bad step marked")
    s.add_argument("trace")
    c = sub.add_parser("compare", parents=[common], help="where a bad run leaves the path of a healthy one")
    c.add_argument("trace")
    c.add_argument("good", nargs="?")
    sub.add_parser("review", parents=[common], help="confirm or reject each finding, rejected ones are remembered")
    o = sub.add_parser("page", parents=[common], help="write the findings as one HTML file")
    o.add_argument("--out", default="badstep.html")
    w = sub.add_parser("serve", parents=[common], help="open the findings on this computer, with a yes and a no for each")
    w.add_argument("--port", type=int, default=8790)
    k = sub.add_parser("score", parents=[common], help="measure the findings against known answers")
    k.add_argument("answers", help="JSON file: {run id: step, or null for a healthy run}")
    args = p.parse_args(argv)
    try:
        with trace.tracing(not args.no_tracing):
            {"find": find, "load": load, "show": show, "compare": compare, "review": review, "page": report, "serve": serve, "score": score}[args.do](args)
    except (RuntimeError, OSError, ValueError) as e:
        print(f"badstep: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
