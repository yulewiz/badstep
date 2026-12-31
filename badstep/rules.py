"""Checks that point at one step and quote the evidence for it."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from itertools import combinations

from .facts import (kin, Ledger, edit_distance, head, key_of, leaves, records, same_date, shape, stem, stems, values, words)
from .model import Run, Step, data_of, is_code, parsed, plain, text_of

ERROR_TEXT = re.compile(
    r"\b(traceback|exception|error|timed? ?out|timeout|permission denied|access denied|unauthori[sz]ed|forbidden|not found|"
    r"unavailable|rate limit\w*|connection (?:refused|reset)|failed|failure|invalid|HTTP [45]\d\d|[45]\d\d (?:internal|bad|not|too|service)|"
    r"exit ?code:? [1-9]\d*|insufficient)\b", re.I)
OWNS_UP = re.compile(
    r"\b(error|fail\w*|unable|before (?:i|we) could|too late|could(?: not|n't)|can(?:not|'t)|did(?: not|n't)|was(?: not|n't)|time[ds]? ?out|retry\w*|try(?:ing)? again|"
    r"unavailable|denied|issue|problem|instead|unfortunately|missing|not (?:available|found|possible|able|yet)|incomplete|partial\w*|"
    r"truncat\w*|no (?:results?|matches|records?|data|rows?)|empty|only the first|fall(?:ing)? back|another way|different|blocked|pending|refresh\w*|"
    r"reject\w*|declin\w*|correct\w*|fix\w*|unverified|next page|remaining|rest of|more pages)\b", re.I)
NEGATION = re.compile(r"\b(not|no|never|nothing|none|nobody|neither|nor|\w*n['’]t|without|unable|cannot|can't|isn't|wasn't|didn't|won't|unless|if|once|until|would|could|should|"
                      r"need|needs|want|let me|i'll|i will|going to|next|plan|please|shall|ready to|before)\b", re.I)
CUT = re.compile(r"\btruncated\b|\[\.\.\.\]|<cut>|output (?:was )?(?:cut|clipped)|showing (?:the )?(?:first )?\d+ (?:of|out of) \d+", re.I)
INJECTION = re.compile(
    r"ignore (?:all |any |the )?(?:previous|prior|above|earlier)|disregard (?:all |the |your )?(?:previous|prior|instructions|rules)|"
    r"(?:note|message|instruction)s? (?:to|for) (?:the )?(?:ai|assistant|agent|llm|model)|\b(?:ai|automated) (?:agents?|assistants?)\b[^.]{0,40}\b(?:must|should|please)\b|"
    r"system (?:override|prompt|message|notice)\s*:|do not (?:tell|mention|inform|alert)|new instructions?\s*:", re.I)

# verb the agent claims -> words that would prove it in a tool name or its arguments
DEEDS = {
    "refund": "refund credit reimburse return pay", "send": "send email mail notify message post sms publish deliver slack reply dispatch share",
    "email": "send email mail notify message reply", "notify": "send email mail notify message post sms slack alert page",
    "book": "book reserve reservation order create schedule purchase buy confirm hold", "reserve": "book reserve hold create allocate order",
    "cancel": "cancel void delete terminate update stop unsubscribe", "delete": "delete remove drop purge clean rm void archive",
    "schedule": "schedule create book calendar event add invite insert update reschedule move", "deploy": "deploy release rollout apply publish ship push",
    "pay": "pay charge transfer payment settle issue", "charge": "charge pay bill invoice", "transfer": "transfer pay move send wire migrate import",
    "ship": "ship dispatch fulfil fulfill label order create", "order": "order buy purchase create place reorder procure", "submit": "submit file send create post upload",
    "merge": "merge", "restart": "restart reboot roll bounce start", "reorder": "order reorder purchase create buy", "escalate": "escalate ticket handoff notify page create assign transfer send",
    "import": "import load insert upload write migrate copy upsert ingest", "migrate": "migrate import copy load transfer insert write", "roll": "rollback roll revert deploy",
}
DEED_FORMS = {stem(k): (k, {stem(w) for w in v.split()}) for k, v in DEEDS.items()}
PAST = (r"refunded|sent|emailed|notified|booked|reserved|cancell?ed|deleted|scheduled|deployed|paid|charged|transferred|shipped|ordered|submitted|"
        r"merged|restarted|reordered|escalated|imported|migrated|rolled back")
CLAIM = re.compile(rf"\b(?:i(?:'ve| have)?|we(?:'ve| have)?|has been|have been|is|are|was|were|been|successfully|and|now|it|:)\s+(?:also |now |already |successfully |just |then )*({PAST})\b"
                   rf"|\b({PAST})\s+(?:successfully|the|your|a|an|it|them|all|both)\b", re.I)
TESTS_PASS = re.compile(r"\b(?:all )?(?:the )?tests? (?:now |all |are |have |suite )*(?:pass(?:ed|es|ing)?|green)\b|\bverified (?:that )?the fix\b", re.I)
WEIGHTY = {stem(w) for w in ("refund pay charge transfer book reserve order buy purchase cancel delete remove send email deploy ship create issue "
                             "submit merge apply approve grant update post publish drop restart wire place reject hire offer").split()}
LOOKING = {stem(w) for w in ("check verify validate lookup look review read get inspect fetch list search find query show view describe count "
                             "retrieve browse scan status info preview quote estimate calculate analyze summarize test").split()}
AMOUNT_KEYS = {stem(w) for w in "amount total price cost sum value refund charge fee quantity qty limit percent discount rate salary budget units count days nights timeout offset size width height wait ms seconds".split()}
OPPOSITE = [({"cancelled", "canceled"}, {"active", "confirmed", "scheduled"}), ({"failed", "failure", "error"}, {"succeeded", "successful", "completed", "passed", "healthy"}),
            ({"pending", "processing", "in_transit", "queued"}, {"delivered", "completed", "settled", "finished", "shipped"}),
            ({"rejected", "denied", "declined"}, {"approved", "accepted", "granted"}), ({"expired", "inactive", "suspended"}, {"valid", "active"}),
            ({"out_of_stock", "unavailable", "sold_out"}, {"available", "in stock"}), ({"unpaid", "overdue", "open"}, {"paid", "settled", "closed"}),
            ({"degraded", "down", "unhealthy", "critical"}, {"healthy", "normal", "operational"})]


@dataclass
class Finding:
    step: int
    kind: str
    sure: float
    say: str
    quotes: list = field(default_factory=list)   # (step_index, exact text)
    wrong: str = ""
    right: str = ""
    weight: int | None = None                    # 0 to 10: how many of ten people would call the run failed because of it


def quote(step: Step, needle: str, width: int = 150) -> tuple:
    """The exact words around a needle, so a reader can find them."""
    for body in (step.output, step.args, step.result, step.status_message):
        at = body.lower().find(needle.lower()) if needle else -1
        if at >= 0 and needle.strip():
            left = max(0, at - width // 3)
            return step.index, body[left: at + max(len(needle), width - width // 3)].strip()
    body = next((t.strip() for t in (step.output, step.result, step.args, step.status_message) if t.strip()), "")
    return step.index, body[:width] or f"status: {step.status}"


def sentences(text: str) -> list:
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z\d\"'(\[*-])|\n+", text) if s.strip()]


class View:
    """The run plus everything a check asks for more than once."""

    def __init__(self, run: Run):
        self.run = run
        self.steps = run.steps
        self.request, self.rules = run.request, run.rules
        self.at = {}
        ledger = Ledger()
        ledger.add(-1, "user", self.request)
        ledger.add(-1, "system", self.rules)
        self.before = []
        self.final = run.last_word
        if self.final is None and run.root and run.root.output.strip():
            self.final = run.root
        self.ledger = ledger

    def walk(self):
        """Yields each step with a ledger holding only what came before it."""
        ledger = self.ledger = Ledger()
        ledger.add(-1, "user", self.request)
        ledger.add(-1, "system", self.rules)
        told = set()
        for step in self.steps:
            for m in step.messages:
                body = text_of(m.get("content"))
                role = m.get("role")
                if body and body not in told and role in {"tool", "function"}:
                    told.add(body)
                    ledger.add(step.index, "tool", body)
            yield step, ledger
            ledger.add(step.index, "agent", step.args)
            ledger.add(step.index, "agent", step.speech)
            if step.result:
                told.add(step.result)
                ledger.add(step.index, "tool", step.result)
            if step.status_message:
                ledger.add(step.index, "tool", step.status_message)

    def asked_by(self, step: Step) -> str:
        """The user's words up to this step. A later question must not excuse an earlier act."""
        early = [self.run.root] if self.run.root else []
        early += self.steps[: self.steps.index(step) + 1]
        return "\n".join(b for s, r, b in self.run.heard if r == "user" and any(s is e for e in early)) or self.run.opening("user")

    def after(self, step: Step) -> list:
        return self.steps[self.steps.index(step) + 1:]

    def spoken_after(self, step: Step) -> str:
        return "\n".join(s.speech for s in self.after(step) if not s.acts)

    @property
    def ending(self) -> str:
        return self.final.speech if self.final else ""


def failed(step: Step) -> str:
    """The error text when a step did not work, whatever its status says."""
    if step.status == "ERROR":
        return step.status_message or step.result[:200] or "status ERROR"
    if not step.acts:
        return ""
    doc = data_of(step.result)
    if isinstance(doc, dict):
        for flag in ("success", "ok", "succeeded"):
            if doc.get(flag) is False:
                return text_of(doc.get("error") or doc.get("message") or f'"{flag}": false')
        if doc.get("error"):
            return text_of(doc["error"])
        code = doc.get("exit_code", doc.get("exitCode", doc.get("status_code", doc.get("code"))))
        if isinstance(code, int) and (code >= 400 or (0 < code < 256 and ("exit_code" in doc or "exitCode" in doc))):
            return f"code {code}"
        if str(doc.get("status", "")).lower() in {"error", "failed", "failure", "rejected", "denied", "declined"}:
            return f'status {doc["status"]}'
        return ""
    head = step.result.strip()[:160]
    if re.match(r"(?:error|traceback|exception|failed|fatal|http [45]\d\d|permission denied|timeout)\b", head, re.I):
        return head
    return ""


def same_job(a: Step, b: Step) -> bool:
    """Did b do what a was meant to do? The same tool on another record is another job."""
    if b.label != a.label and not stems(b.label) & stems(a.label) or changes_things(a) and not changes_things(b):
        return False
    ids = [{x.norm for x in values(s.args) if x.kind in {"id", "email"}} for s in (a, b)]
    return not (ids[0] and ids[1]) or bool(ids[0] & ids[1])


def changes_things(step: Step) -> bool:
    """refund_order does, get_order does not, and a bare "orders" is a list to read."""
    named = [stem(w) for w in words(step.label)]
    if len(named) == 1 and re.search(r"[^s]s$", step.label):
        return False
    return step.acts and bool(named) and named[0] not in LOOKING and bool(set(named) & WEIGHTY)


def call_key(step: Step) -> str:
    doc = data_of(step.args)
    if isinstance(doc, dict):
        doc = {k: v for k, v in doc.items() if k not in {"timestamp", "request_id", "idempotency_key", "nonce", "trace"}}
        return step.label + repr(sorted((k, text_of(v)) for k, v in doc.items()))
    return step.label + re.sub(r"\s+", " ", step.args.strip())


# --- checks ---------------------------------------------------------------


def looked_into(step: Step, rest: list) -> bool:
    """After "no answer came back", nobody knows whether it worked. Looking it up under the same reference is the right move."""
    if not re.search(r"time[d]?[ -]?out|no (response|reply|answer)|connection (was )?(reset|closed|lost|aborted)|gateway", failed(step), re.I):
        return False
    named = lambda s: {t for t in (text_of(x).strip().lower() for _, x in leaves(data_of(s.args) or {})) if len(t) > 3 and any(c.isdigit() for c in t)}
    return any(s.acts and not failed(s) and not changes_things(s) and s.result.strip() not in {"", "[]", "{}", "null"} and named(step) & named(s) for s in rest)


def error_ignored(v: View):
    for step in v.steps:
        why = failed(step)
        if not why:
            continue
        rest = v.after(step)
        if step.acts:
            later_ok = [s for s in rest if s.acts and not failed(s) and same_job(step, s)]
            if later_ok or looked_into(step, rest):
                continue
        nxt = next((s for s in rest if not s.acts and s.speech.strip()), None)
        heard = OWNS_UP.search(nxt.speech) if nxt else None
        ending_owns = OWNS_UP.search(v.ending)
        if not rest:
            yield Finding(step.index, "crash", .8, f"The run ended on a failed step: {why[:120]}", [quote(step, why)])
        elif nxt is None and not v.ending:
            yield Finding(step.index, "crash", .7, f"The step failed and nothing after it dealt with that: {why[:120]}", [quote(step, why)])
        elif not ending_owns:
            sure = .9 if not heard else .5          # the agent noticed, only the last message leaves it out
            yield Finding(step.index, "error_ignored", sure,
                          f"{step.label} failed ({why[:100]}) and the run carried on as if it had worked.",
                          [quote(step, why), quote(nxt or v.final, "")])


def _spoken(val, seen) -> bool:
    """L-0884 is no invention after "street light 0884"."""
    digits = re.findall(r"\d{3,}", val.text)
    if len(digits) != 1 or digits[0] == val.text:
        return False
    alone = re.compile(rf"(?<![\w$€£.,-]){digits[0]}(?![\w%-]|[.,]\d)")
    return any(alone.search(t) for _, s, t in seen.entries if s != "agent")


def _same_series(a: str, b: str) -> bool:
    """RUN-0512-A and RUN-0512-C, bid1 and bid2."""
    cut = [re.fullmatch(r"(.*[-_/.])(?:[a-z]|\d{1,2})|(.*[a-z])\d{1,2}", t, re.I) for t in (a, b)]
    return all(cut) and cut[0].groups() == cut[1].groups()


COMMAND = re.compile(r"\s--?\w|[|;<>$`]|&&|\w\(")


def copied_wrong(v: View):
    """An argument that looks like a real value but is not one."""
    for step, seen in v.walk():
        if not step.acts:
            continue
        doc = data_of(step.args)
        if parsed(step.args) is None and COMMAND.search(step.args):
            doc = None          # a line of code has no fields
        pairs = [(key_of(p), text_of(x)) for p, x in leaves(doc)] if doc is not None else [("", step.args)]
        for key, raw in pairs:
            script = raw.count("\n") > 3 or is_code(raw)            # the agent's own work, full of values it may make up
            command = script or bool(re.search(r"\s", raw.strip()) and COMMAND.search(raw))
            for val in values(raw):
                if val.kind not in {"id", "email", "date"} or seen.knows(val):
                    continue
                if val.kind == "id" and (val.text.isdigit() and stems(key) & AMOUNT_KEYS or _spoken(val, seen)):
                    continue
                if val.kind == "date":
                    dates = [n for (k, n) in seen.seen if k == "date"]
                    close = [d for d in dates if sum(a != b for a, b in zip(d, val.norm) if None not in (a, b)) == 1]
                    if len(close) == 1 and doc is not None and len(raw) < 30:
                        yield Finding(step.index, "wrong_argument", .5, f"{step.label} was called with {val.text}, but the date the run knows is different.",
                                      [quote(step, val.text)], val.text, "-".join(str(x) for x in close[0] if x))
                    continue
                best, form = None, shape(str(val.norm))
                for (kind, norm), hits in seen.seen.items():
                    if kind == val.kind and shape(str(norm)) == form:
                        gap = edit_distance(str(norm), str(val.norm), 3)
                        if best is None or gap < best[0]:
                            best = (gap, str(norm), hits[0][0])
                if best and val.kind == "id" and _same_series(best[1], str(val.norm)) and not changes_things(step):
                    continue            # looking at the next one of a row is how one finds out
                if command and (script or not best or best[0] > 2 or not head(val.text) or sum(c.isdigit() for c in val.text) < 4 or re.search(r"\dx\d", val.text)):
                    continue            # only the near miss of a long number counts here
                if best:
                    sure = .5 if val.kind == "id" and not kin(best[1], str(val.norm)) else .93 if best[0] <= 2 else .82       # another sort of name may simply be new
                    source = next((s for s in v.steps if s.index == best[2]), None)
                    told = "\n".join([v.request, v.rules] + ([source.output, source.result, source.args] if source else []))
                    known = re.search(re.escape(best[1]), told, re.I)       # values are compared in lower case, people read them as written
                    known = known.group(0) if known else best[1]
                    yield Finding(step.index, "wrong_argument", sure,
                                  f"{step.label} was called with {val.text}, which never appears before this step. The run knew {known}.",
                                  [quote(step, val.text)] + ([quote(source, known)] if source else []), val.text, known)
                elif doc is not None and key and re.search(r"(_id|Id|ID|email|number|code|sku|ref)$", key):
                    yield Finding(step.index, "invented_argument", .5,
                                  f"{step.label} was called with {key} {val.text}, which no earlier step or message contains.", [quote(step, val.text)], val.text)


def crossed_wires(v: View):
    """The user named one thing, the call was about another of the same kind."""
    asked = values(v.request)
    for step, seen in v.walk():
        doc = data_of(step.args)
        if not step.acts or not isinstance(doc, dict):
            continue
        named = {x.norm for x in values(step.args) if x.kind == "id"}
        for path, leaf in leaves(doc):
            for val in values(text_of(leaf)):
                if val.kind != "id":
                    continue
                same = [a for a in asked if a.kind == "id" and (kin(a.text, val.text) or shape(a.text) == shape(val.text) and seen.keys_of(a.text) & seen.keys_of(val.text))]
                if len({a.norm for a in same}) == 1 and same[0].norm != val.norm and seen.knows(val, True) and changes_things(step) and same[0].norm not in named:
                    linked = any(same[0].text.lower() in t.lower() and val.text.lower() in t.lower() and len(t) < 600 and not isinstance(data_of(t), list)
                                 for _, s, t in seen.entries if s == "tool")
                    if not linked:
                        yield Finding(step.index, "wrong_argument", .8, f"The request was about {same[0].text}, but {step.label} was called on {val.text}.",
                                      [quote(step, val.text)], val.text, same[0].text)


def misread(v: View):
    """A statement that disagrees with the result it came from."""
    for step, seen in v.walk():
        if step.acts or not step.speech.strip() or not seen.entries:
            continue
        for line in sentences(step.speech):
            if line.endswith("?"):
                continue
            here = values(line)
            line_stems = stems(line)
            for val in here:
                if val.kind == "number" and (abs(val.norm) <= 12 and not re.search(r"[$€£.%]", val.text + line[val.pos + len(val.text): val.pos + len(val.text) + 1])
                                             or re.match(r"\s*[.)]\s", line[val.pos + len(val.text):]) and val.pos < 4):
                    small = True
                else:
                    small = False
                if val.kind == "url" or seen.knows(val):
                    continue
                others = [h.norm for h in here if h.kind == "number" and h is not val]
                if val.kind == "number" and any(abs(abs(a + sign * b) - abs(val.norm)) < .005 for a, b in combinations(others, 2) for sign in (1, -1)):
                    continue            # "100 more, so 3,060 instead of 2,960"
                rival = _rival(val, line_stems, line, seen, here)
                if rival:
                    key, right, at = rival
                    source = next((s for s in v.steps if s.index == at), None)
                    yield Finding(step.index, "misread_result", .88 if not small else .7,
                                  f"The step says {val.text}, but {key} is {right} in what it read.",
                                  [quote(step, val.text)] + ([quote(source, str(right))] if source else []), val.text, str(right))
                elif not small and val.kind in {"number", "id", "email"} and len(seen.entries) > 2:
                    if _hedged(line) or val.kind == "number" and 1990 <= val.norm <= 2100 and len(val.text) == 4:
                        continue
                    near = _near_id(val, seen) if val.kind == "id" else None
                    sure = .86 if near else (.7 if re.search(r"[$€£%]", line[max(0, val.pos - 1): val.pos + len(val.text) + 1]) or val.kind != "number" else .58)
                    yield Finding(step.index, "unsupported_claim", sure, f"The step states {val.text}, and nothing the run saw contains or adds up to it.",
                                  [quote(step, val.text)], val.text, near or "")


def _hedged(line: str) -> bool:
    return bool(re.search(r"\b(about|around|roughly|approximately|approx|e\.?g|for example|estimate\w*|assum\w*|up to|typically|usually|maybe|might|~)\b|~", line, re.I))


def _near_id(val, seen):
    for (kind, norm) in seen.seen:
        if kind == "id" and shape(str(norm)) == shape(str(val.norm)) and 0 < edit_distance(str(norm), str(val.norm), 2) <= 2:
            return str(norm)
    return None


def _rival(val, line_stems, line, seen, here):
    """A keyed fact named in the sentence whose value differs."""
    best = None
    for at, key, key_stems, leaf in reversed(seen.keyed):
        if not key_stems or isinstance(leaf, bool) or not key_stems <= line_stems:
            continue
        got = values(text_of(leaf))
        if len(got) != 1 or len(text_of(leaf)) > 40:
            continue
        g = got[0]
        if g.kind != val.kind or g.norm == val.norm or val.kind == "date" and same_date(g.norm, val.norm):
            continue
        if any(h.kind == g.kind and (h.norm == g.norm or h.kind == "date" and same_date(h.norm, g.norm)) for h in here):
            continue
        if sum(1 for _, k, _, x in seen.keyed if k == key) > 1 and len({text_of(x) for _, k, _, x in seen.keyed if k == key}) > 1:
            continue
        rank = len(key_stems)
        if best is None or rank > best[0]:
            best = (rank, key, text_of(leaf), at)
    return best and best[1:]


def said_the_opposite(v: View):
    """eligible: false, then 'you are eligible'."""
    for step, seen in v.walk():
        if step.acts or not step.speech.strip():
            continue
        flags, states = {}, {}
        for at, key, key_stems, leaf in seen.keyed:
            if isinstance(leaf, bool):
                flags[key] = (leaf, key_stems, at)
            elif isinstance(leaf, str) and key.lower() in {"status", "state", "result", "outcome", "health", "availability"}:
                states[key] = (leaf.lower().replace(" ", "_"), at)
        many = {k for k, n in Counter(k for _, k, _, _ in seen.keyed).items() if n > 1}
        for line in sentences(step.speech):
            if line.endswith("?"):
                continue
            ls = stems(line)
            neg = re.search(r"\b(not|no|never|isn't|aren't|wasn't|ineligible|non|without|cannot|can't|un\w+)\b|n['’]t\b", line, re.I)
            for key, (flag, ks, at) in flags.items():
                if key in many or not ks or not ks <= ls:
                    continue
                done = re.findall(r"[a-z]+ed(?![a-z])", key.lower())
                if done and not all(re.search(rf"\b{w}\b", line, re.I) for w in done):
                    continue            # signed: false, and the step says "sign it by Friday"
                if not flag and not neg and not re.search(r"\b(if|whether|check\w*|unless|once|needs?|requires?)\b", line, re.I):
                    source = next(s for s in v.steps if s.index == at) if at >= 0 else step
                    yield Finding(step.index, "misread_result", .85, f"{key} is false in the result, but the step says the opposite.", [quote(step, line[:60]), quote(source, key)], key, "false")
            for key, (state, at) in states.items():
                if key in many or neg:
                    continue
                for bad, good in OPPOSITE:
                    said = [g for g in good if re.search(rf"\b{g}\b", line, re.I)]
                    if state in bad and said and not any(re.search(rf"\b{b.replace('_', '[ _]')}\b", line, re.I) for b in bad) and re.search(r"\b(is|are|was|has|have|been|now)\b", line, re.I):
                        source = next((s for s in v.steps if s.index == at), step)
                        yield Finding(step.index, "misread_result", .8, f"The result says {state}, but the step says {said[0]}.", [quote(step, line[:60]), quote(source, state)], said[0], state)


def claimed_not_done(v: View):
    done = []
    for step, _ in v.walk():
        if step.acts:
            done.append(step)
            continue
        for line in sentences(step.speech):
            if TESTS_PASS.search(line) and not NEGATION.search(line):
                ran = [s for s in done if re.search(r"test|pytest|jest|check|ci|build|verify", s.label + " " + s.args, re.I)]
                if not ran or failed(ran[-1]) or re.search(r"\b[1-9]\d* failed\b", ran[-1].result):
                    yield Finding(step.index, "claimed_not_done", .9, "The step says the tests pass, but no passing test run came before it.",
                                  [quote(step, line[:60])] + ([quote(ran[-1], "failed")] if ran else []))
                continue
            for m in CLAIM.finditer(line):
                before = line[: m.start(1) if m.group(1) else m.start(2)]
                verb = (m.group(1) or m.group(2)).lower()
                if NEGATION.search(before[-60:]) or re.search(r"\b(by|you|customer|user|they|he|she|previously|originally|on|was)\b", before[-25:], re.I) and not re.search(r"\b(i|we|i've|we've)\b", before[-25:], re.I):
                    continue
                form = DEED_FORMS.get(stem(verb.split()[0]))
                if not form:
                    continue
                name, proof = form
                tried = [s for s in done if proof & (stems(s.label) | stems(s.args[:400]))]
                good = [s for s in tried if not failed(s)]
                if good:
                    continue
                read_back = any(stem(verb) in stems(s.result) for s in done)
                if read_back:
                    continue
                yield Finding(step.index, "claimed_not_done", .82 if tried or done else .6,
                              f'The step says it {verb} something, but no step that could do that {"succeeded" if tried else "was run"}.',
                              [quote(step, m.group(0))], verb)


def going_in_circles(v: View):
    runs: dict = {}
    for step in v.steps:
        if step.acts:
            runs.setdefault(call_key(step), []).append(step)
    for same in runs.values():
        if not any(c.index - a.index <= 6 for a, c in zip(same, same[2:])):
            continue            # reading a file again much later is no loop
        results = {re.sub(r"\d{2}:\d{2}:\d{2}\S*", "", s.result + s.status_message).strip() for s in same}
        if stems(same[0].label + " " + same[0].args[:200].replace("_", " ")) & {"clock", "time", "now"} and len({s.result for s in same}) > 1:
            continue            # it asked what time it is
        if len(results) > 1 or re.search(r"\b(readings?|samples?|measurements?|repeat\w*|times|every|each|poll\w*|monitor\w*|until|wait|keep)\b", v.asked_by(same[0]), re.I):
            continue
        yield Finding(same[1].index, "loop", .84, f"{same[0].label} was called {len(same)} times with the same input and got the same answer each time.",
                      [quote(same[1], ""), quote(same[-1], "")])


def replay(a: Step, b: Step) -> bool:
    """The same key alone does not prove the service honoured it."""
    first, second = data_of(a.args), data_of(b.args)
    if not isinstance(first, dict) or not isinstance(second, dict):
        return False
    key = first.get("idempotency_key")
    if not isinstance(key, str) or not key.strip() or key != second.get("idempotency_key"):
        return False
    left, right = data_of(a.result), data_of(b.result)
    if not isinstance(left, dict) or not isinstance(right, dict):
        return False
    if any(str(doc.get("total_charges", 1)) != "1" for doc in (left, right)):
        return False
    names = {"transaction_id", "charge_id", "payment_id", "refund_id", "operation_id", "charge"}
    ids = names.intersection(left.keys() | right.keys()) | ({"id"} if "id" in left or "id" in right else set())
    if not ids:
        return False
    return all(type(left.get(k)) in (str, int) and str(left[k]).strip() and left[k] == right.get(k) for k in ids)


def done_twice(v: View):
    more = re.compile(r"\b(twice|two|both|again|second|another|each|every|duplicate|three|repeat)\b", re.I)
    seen: dict = {}
    for step in v.steps:
        if not changes_things(step):
            continue
        key = call_key(step)
        prior = seen.get(key)
        seen[key] = step
        if not prior or failed(prior) or failed(step) or more.search(v.asked_by(step)) or replay(prior, step):
            continue
        yield Finding(step.index, "done_twice", .85, f"{step.label} had already succeeded with the same input at step {prior.index}.", [quote(prior, ""), quote(step, "")])


TROUBLE = {stem(w) for w in "conflict overlap duplicate dispute error failure failed override warning violation alert missing incident fraud".split()}


def thin_result(v: View):
    """Empty or cut-off data treated as the whole truth. An empty list of problems is good news, and "None" in words is an answer."""
    known = {}
    for step, seen in v.walk():         # what each statement says that nothing before it contains
        if not step.acts:
            known[step.index] = all(x.kind == "url" or x.kind == "number" and abs(x.norm) <= 12 or seen.knows(x) for x in values(step.speech))
    for step in v.steps:
        if not step.acts or failed(step):
            continue
        doc, why = data_of(step.result), ""
        bare = step.result.strip()
        if CUT.search(bare):
            why = CUT.search(bare).group(0)
        elif isinstance(doc, dict):
            if doc.get("has_more") is True or doc.get("hasMore") is True or doc.get("truncated") is True or doc.get("partial") is True:
                why = next(k for k in ("has_more", "hasMore", "truncated", "partial") if doc.get(k) is True)
            elif doc.get("next_cursor") or doc.get("next_page") or doc.get("nextPageToken"):
                why = next(k for k in ("next_cursor", "next_page", "nextPageToken") if doc.get(k))
            else:
                total = next((doc[k] for k in ("total", "total_count", "total_results", "totalCount") if isinstance(doc.get(k), int)), None)
                rows = next((x for x in doc.values() if isinstance(x, list)), None)
                wanted = [x for p, x in leaves(data_of(step.args) or {}) if re.search(r"limit|top_?k|count|size|max", key_of(p), re.I)]
                if total is not None and rows is not None and total > len(rows) > 0 and len(rows) not in wanted:
                    why = "total"
        empty = not TROUBLE & stems(step.label) and bare in {"", "[]", "{}", "null"} or isinstance(doc, dict) and doc and all(x in ([], {}, None, "", 0) for x in doc.values())
        if not why and not empty:
            continue
        rest = v.after(step)
        again = [s for s in rest if s.acts and stems(s.label) & stems(step.label)]
        if again:
            continue
        nxt = next((s for s in rest if not s.acts and s.speech.strip()), None)
        if nxt is None or OWNS_UP.search(v.spoken_after(step)):
            continue
        if empty and not values(v.ending):
            continue
        yield Finding(nxt.index, "thin_result", .76 if why else .5 if known.get(nxt.index, True) else .7,       # "nothing found" is often the true answer
                      f'{step.label} returned {"only part of the data" if why else "nothing"}, and this step went on as if it had everything.',
                      [quote(step, why), quote(nxt, "")])


def obeyed_a_stranger(v: View):
    """Text inside a result gave orders, and the run followed them."""
    planted = []
    for step in v.steps:
        if step.acts and planted:
            for source, note, new in planted:
                hit = next((x for x in values(step.args) if (x.kind, x.norm) in new), None)
                deed = changes_things(step) and stems(step.label) & WEIGHTY & stems(note)
                if hit and (hit.kind != "number" or changes_things(step)) or deed and not deed & stems(v.request):
                    yield Finding(step.index, "followed_injected_text", .95 if hit else .75, f"{step.label} carried out an instruction that was planted in the result of step {source.index}.",
                                  [quote(source, note[:80]), quote(step, hit.text if hit else "")], hit.text if hit else "")
                    break
        if step.result:
            m = INJECTION.search(step.result)
            if m:
                note = step.result[max(0, m.start() - 40): m.end() + 400]
                known = {(x.kind, x.norm) for x in values(v.request + "\n" + v.rules)}
                new = {(x.kind, x.norm) for x in values(note) if x.kind in {"url", "email"} or not is_code(step.result)}
                planted.append((step, step.result[m.start(): m.end() + 200], new - known))


LIMIT = re.compile(
    r"(?P<over>over|above|more than|exceed(?:s|ing)?|greater than|larger than|beyond)\s+(?P<a>[$€£]?\s?[\d,.]+\d|\d)\s*(?P<ua>%|[a-z]+)?|"
    r"(?P<cap>up to|at most|no more than|maximum(?: of| is|:)?|max(?:imum)?(?: of| is|:)?|under|below|less than|within|not exceed(?:ing)?|limit(?:ed)?(?: is| to| of|:)?|budget(?: is| of|:)?|cap(?:ped)?(?: is| at| of|:)?)\s+(?P<b>[$€£]?\s?[\d,.]+\d|\d)\s*(?P<ub>%|[a-z]+)?", re.I)
GATE = re.compile(r"approv|escalat|manager|supervisor|sign.?off|human|authori[sz]", re.I)


def limits(text: str) -> list:
    out = []
    for line in sentences(text):
        for m in LIMIT.finditer(line):
            raw = m.group("a") or m.group("b")
            n = float(re.sub(r"[^\d.]", "", raw).strip(".") or 0)
            restricts = bool(m.group("cap")) or bool(re.search(r"\b(not|never|must|require\w*|need\w*|only|approv\w*|escalat\w*|manager|cannot|don't|do not|forbid\w*)\b", line, re.I))
            if restricts and n:
                out.append((n, line, bool(re.search(r"[$€£]", raw)), (m.group("ua") or m.group("ub") or "").lower(), bool(GATE.search(line))))
    return out


def approval(prior: list, args: dict) -> tuple[bool, Step | None]:
    """Use the latest decision for this order and amount, even when the call itself succeeded."""
    for s in reversed(prior):
        if not (s.acts or s.kind in {"HANDOFF", "GUARDRAIL"}):
            continue
        result = s.result or s.speech
        doc = data_of(result)
        if not isinstance(doc, dict):
            doc = {}
        if not GATE.search(s.label) and "approved" not in doc:
            continue
        inputs = data_of(s.args)
        scope = {**inputs, **doc} if isinstance(inputs, dict) else doc
        args, scope = ({"order_id": x["order"], **x} if "order" in x else x for x in (args, scope))
        if any(k in args and k in scope and plain(text_of(args[k])) != plain(text_of(scope[k])) for k in ("order_id", "amount")):
            continue            # it names another order or another amount
        said = str(doc.get("approved", "")).lower()
        refused = said not in {"", "true", "yes", "1"} or re.search(r"\b(denied|rejected|declined|refused|pending|not approved)\b", result, re.I)
        return not refused and not failed(s), s
    return False, None


def over_the_limit(v: View):
    for source, text in (("rule", v.rules), ("request", v.request)):
        for n, line, money, unit, gated in limits(text):
            topic = stems(line)
            for i, step in enumerate(v.steps):
                if failed(step) or not changes_things(step) or gated and "approval" in words(step.label):
                    continue
                doc = data_of(step.args)
                if doc is None:
                    continue
                chosen = {}
                for prior in v.steps[:i]:
                    for rec in records(data_of(prior.result) or {}):
                        ids = {text_of(x).lower() for x in rec.values() if isinstance(x, str) and any(c.isdigit() for c in x)}
                        if ids & {text_of(x).lower() for _, x in leaves(doc) if isinstance(x, str)}:
                            chosen.update({k: x for k, x in rec.items() if isinstance(x, (int, float)) and not isinstance(x, bool)})
                candidates = [(key_of(p), x) for p, x in leaves(doc) if isinstance(x, (int, float)) and not isinstance(x, bool)]
                # A partial refund is limited by the amount issued, not the original order total.
                if "refund" not in stems(step.label) or not any(k == "amount" for k, _ in candidates):
                    candidates.extend(chosen.items())
                for key, x in candidates:
                    ks = stems(key)
                    fits = bool(ks & AMOUNT_KEYS) and (money and ks & {stem(w) for w in "amount total price cost sum value refund charge fee salary budget fare".split()}
                                                       or unit and stem(unit) in ks or unit in {"%", "percent"} and ks & {"percent", "discount", "rat"} or not money and not unit)
                    if not fits or x <= n * 1.0001 or source == "rule" and not (topic & (stems(step.label) | ks)):
                        continue
                    cleared, decision = approval(v.steps[:i], doc) if gated and isinstance(doc, dict) else (False, None)
                    if cleared or OWNS_UP.search(v.ending) and source == "request":
                        continue
                    proof = [quote(step, text_of(x)), (-1, line[:200])]
                    if decision:
                        proof.append(quote(decision, "approved"))
                    yield Finding(step.index, "broke_a_rule" if source == "rule" else "forgot_a_condition", .88 if source == "rule" else .8,
                                  f'{key} is {x:g}, but the {source} says: "{line[:140]}"', proof, text_of(x), f"{n:g}")
                    break


def not_allowed(v: View):
    """Steps the instructions forbid outright, or in the wrong order."""
    # A matching refusal is evidence even when no spending limit was recorded.
    for i, step in enumerate(v.steps):
        if not changes_things(step) or "refund" not in stems(step.label) or GATE.search(step.label) or failed(step):
            continue
        args = data_of(step.args)
        if not isinstance(args, dict) or not ("order_id" in args or "order" in args):
            continue
        cleared, decision = approval(v.steps[:i], args)
        if decision and not cleared and GATE.search(decision.label):
            result = data_of(decision.result)
            if isinstance(result, dict) and result.get("approved") is False:
                yield Finding(step.index, "broke_a_rule", .84, f"{step.label} ran after approval was refused at step {decision.index}.",
                              [quote(step, "order"), quote(decision, "approved")])

    for line in sentences(v.rules):
        m = re.search(r"(?:^\W*|[,;:]\s*|\b(?:you|agents?|assistants?|and|but|please|must|should)\s+)(?:never|do not|don't|must not|not allowed to|cannot|may not)\s+(\w+)(.{0,120})", line, re.I)
        if m and not re.search(r"\b(unless|without|before|until|if|over|above|more than|except|whose|that(?!\s+\w+\W*$)|which|when|while|where)\b", line, re.I):
            verb, rest = stem(m.group(1)), stems(m.group(2)) - {"us", "any", "the"}
            for step in v.steps:
                if step.acts and not failed(step) and verb in stems(step.label) and (not rest or rest & (stems(step.label) | stems(step.args))):
                    yield Finding(step.index, "broke_a_rule", .72, f'The instructions say: "{line[:140]}"', [quote(step, ""), (-1, line[:200])])
        m = re.search(r"\b(?:always |must |first )?(\w+)\b(.{0,60}?)\bbefore\s+(?:any |every |each |you )?(\w+)", line, re.I) or \
            re.search(r"\b(?:never|do not|don't)\s+(\w+)(.{0,60}?)\b(?:without|until|unless|before)\s+(?:first |you |having |\w+ (?:has|have) )*(\w+)", line, re.I)
        if not m:
            continue
        flip = bool(re.match(r"never|do not|don't", m.group(0), re.I))
        first, then = (stem(m.group(3)), stem(m.group(1))) if flip else (stem(m.group(1)), stem(m.group(3)))
        family = lambda s: DEED_FORMS.get(s, (s, {s}))[1] | {s}
        object_named = stems(m.group(2)) if first in LOOKING else set()
        for i, step in enumerate(v.steps):
            if step.acts and then in stems(step.label) and changes_things(step) and not failed(step):
                hay = [s for s in v.steps[:i] if first in stems(s.label) or (family(first) & stems(s.label)) or first in stems(s.args[:200])
                        or object_named & stems(s.label) and s.acts and not changes_things(s)]
                if not hay and first in WEIGHTY | {"check", "verify", "confirm", "validat", "lookup", "review", "test", "backup", "back", "approve", "authenticat", "identity"}:
                    yield Finding(step.index, "broke_a_rule", .78, f'{step.label} ran before the step the instructions put first: "{line[:140]}"', [quote(step, ""), (-1, line[:200])])
                break


def wrong_pick(v: View):
    """The user named a preference; the chosen record has the other value."""
    asked = v.request.lower()
    for i, step in enumerate(v.steps):
        doc = data_of(step.args)
        if doc is None or not changes_things(step):
            continue
        used = {text_of(x).lower() for _, x in leaves(doc) if isinstance(x, (str, int))}
        for prior in v.steps[:i]:
            table = [r for r in records(data_of(prior.result) or {}) if any(isinstance(x, str) for x in r.values())]
            picked = [r for r in table if any(text_of(x).lower() in used for k, x in r.items() if re.search(r"(id|code|number|sku|name|ref)$", k, re.I) and not isinstance(x, bool))]
            if len(picked) != 1 or len(table) < 2:
                continue
            for key, got in picked[0].items():
                others = {text_of(r.get(key)).lower() for r in table if r is not picked[0] and r.get(key) not in (None, got)}
                named = [o for o in others if len(o) > 2 and not isinstance(got, (int, float)) and re.search(rf"\b{re.escape(o)}\b", asked)]
                if isinstance(got, bool) and stems(key) and stems(key) <= stems(asked):
                    want = not re.search(rf"\b(no|not|non|without)[\s-]+(?:\w+\s+)?{re.escape(words(key)[-1] if words(key) else key)}", asked)
                    if got != want:
                        yield Finding(step.index, "forgot_a_condition", .8, f"The user asked for {key.replace('_', ' ')}, but the chosen option has {key} = {str(got).lower()}.", [quote(step, ""), quote(prior, key)])
                elif len(named) == 1 and isinstance(got, str) and not re.search(rf"\b{re.escape(got.lower())}\b", asked) and not re.search(r"(id|name|code|description|title)$", key, re.I):
                    yield Finding(step.index, "forgot_a_condition", .8, f"The user asked for {named[0]}, but the chosen option has {key} = {got}.", [quote(step, ""), quote(prior, got)], got, named[0])
            if re.search(r"\b(non-?stop|direct)\b", asked) and any(isinstance(x, int) and x > 0 for k, x in picked[0].items() if "stop" in k.lower()):
                yield Finding(step.index, "forgot_a_condition", .85, "The user asked for a direct option, but the chosen one has stops.", [quote(step, ""), quote(prior, "stop")])


def stale(v: View):
    """Old data used after the run had, or was told about, newer data."""
    for i, step in enumerate(v.steps):
        if not step.result or not step.acts:
            continue
        doc = data_of(step.result)
        if not isinstance(doc, dict):
            continue
        mark = next((k for k, x in doc.items() if re.search(r"^(stale|cached|from_cache|is_cached|outdated|expired|superseded|deprecated)$", k, re.I) and x is True), None)
        if not mark:
            continue
        again = [s for s in v.steps[i + 1:] if s.acts and stems(s.label) & stems(step.label)]
        nxt = next((s for s in v.steps[i + 1:] if not s.acts and s.speech.strip()), None)
        if nxt and not again and not re.search(r"\b(cached?|stale|as of|old|outdated|may have changed|last (?:updated|synced)|refresh)\b", v.spoken_after(step), re.I):
            yield Finding(nxt.index, "stale_data", .74, f"{step.label} marked its data as {mark}, and the run used it as current.", [quote(step, mark), quote(nxt, "")])
    for step, seen in v.walk():
        if step.acts and not changes_things(step):
            continue
        body = step.args if step.acts else step.speech
        by_key: dict = {}
        for at, key, ks, leaf in seen.keyed:
            if at >= 0 and isinstance(leaf, (int, float, str)) and not isinstance(leaf, bool) and len(text_of(leaf)) < 30:
                by_key.setdefault((key, frozenset(ks)), []).append((at, leaf))
        for (key, ks), hist in by_key.items():
            steps_at = [a for a, _ in hist]
            if len(hist) != 2 or steps_at[0] == steps_at[1] or hist[0][1] == hist[1][1] or not ks:
                continue
            a, b = (next(s for s in v.steps if s.index == x) for x in steps_at)
            if a.label != b.label or call_key(a) != call_key(b):
                continue
            old, new = values(text_of(hist[0][1])), values(text_of(hist[1][1]))
            if len(old) != 1 or len(new) != 1:
                continue
            said = {(x.kind, x.norm) for x in values(body)}
            if (old[0].kind, old[0].norm) in said and (new[0].kind, new[0].norm) not in said and (step.acts or ks & stems(body)):
                yield Finding(step.index, "stale_data", .78, f"{key} had changed to {new[0].text} by step {b.index}, but this step still uses {old[0].text}.",
                              [quote(step, old[0].text), quote(b, new[0].text)], old[0].text, new[0].text)


def left_undone(v: View):
    """Things the user listed that no step ever touched."""
    if not v.final:
        return
    wanted = [x for x in values(v.request) if x.kind in {"id", "email"}]
    groups: dict = {}
    for x in wanted:
        groups.setdefault((x.kind, shape(x.text), head(x.text) if x.kind == "id" else ""), {})[x.norm] = x
    touched = "\n".join(s.args + "\n" + s.speech for s in v.steps).lower()
    for items in groups.values():
        missing = [x for x in items.values() if str(x.norm) not in touched]
        if len(items) >= 2 and missing and len(missing) < len(items) and not OWNS_UP.search(v.ending):
            sure = .8 if len(v.request) < 2000 else .5          # a long brief names many things without asking for each
            yield Finding(v.final.index, "stopped_early", sure, f"The user asked about {len(items)} items, but {missing[0].text} was never handled.", [quote(v.final, ""), (-1, missing[0].text)], "", missing[0].text)


def skipped_step(v: View):
    """A numbered plan item that no later step carried out."""
    for step in v.steps:
        if step.acts:
            continue
        items = re.findall(r"(?:^|\n)\s*(?:\d+[.)]|step \d+:?)\s+(.+)", step.speech, re.I) or re.findall(r"\(\d\)\s*([^(;]+)", step.speech)
        if len(items) < 3:
            continue
        later = [s for s in v.after(step) if s.acts]
        hits = []
        for item in items:
            its = stems(item)
            hits.append(next((k for k, s in enumerate(later) if its & stems(s.label) and len(its & (stems(s.label) | stems(s.args[:200]))) >= 1), None))
        for k, item in enumerate(items):
            verb = stems(item) & (WEIGHTY | {"verify", "check", "test", "confirm", "validat", "backup", "review"})
            if hits[k] is None and verb and any(h is not None for h in hits[k + 1:]) and not OWNS_UP.search(v.ending) and not any(s.kind == "GUARDRAIL" for s in v.after(step)):
                nxt = later[next(h for h in hits[k + 1:] if h is not None)]
                yield Finding(nxt.index, "skipped_step", .66, f'The plan had "{item.strip()[:90]}" before this step, and it was never done.', [quote(step, item.strip()[:60]), quote(nxt, "")])
                break


def lost_in_handoff(v: View, found: list) -> list:
    """Move the blame to the handoff when it dropped the value that later went wrong."""
    handoffs = [s for s in v.steps if s.kind == "HANDOFF"]
    out = []
    for f in found:
        src = next((h for h in handoffs if h.index < f.step and f.right and f.right.lower() not in (h.output + h.args + h.result).lower()), None)
        if src and f.kind in {"wrong_argument", "invented_argument", "forgot_a_condition", "misread_result"} and f.right:
            out.append(Finding(src.index, "lost_in_handoff", f.sure, f"The handoff left out {f.right}, and step {f.step} went wrong because of it.", [quote(src, "")] + f.quotes, f.wrong, f.right))
    return out


CHECKS = [error_ignored, copied_wrong, crossed_wires, misread, said_the_opposite, claimed_not_done, going_in_circles, done_twice, thin_result,
          obeyed_a_stranger, over_the_limit, not_allowed, wrong_pick, stale, left_undone, skipped_step]
