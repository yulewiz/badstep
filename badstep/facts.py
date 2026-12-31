"""What was said, by whom, and whether a value was ever really seen."""

from __future__ import annotations

import re
from bisect import bisect
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from itertools import combinations
from typing import Any, Iterator

from .model import data_of, text_of

MONTHS = {m: i + 1 for i, m in enumerate(
    "january february march april may june july august september october november december".split())}
MONTHS.update({k[:3]: v for k, v in list(MONTHS.items())})
_MONTH = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
URL = re.compile(r"https?://[^\s\"'<>)\]}]+")
ISO_DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})(?!\d)")
WORD_DATE = re.compile(rf"\b({_MONTH})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(\d{{4}}))?\b", re.I)
DATE_WORD = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTH})\.?(?:,?\s+(\d{{4}}))?\b", re.I)
CLOCK = re.compile(r"(?<!\d)(\d{1,2}):(\d{2})(?::\d{2})?\s*(am|pm)?\b", re.I)
IDENT = re.compile(r"(?<!\s-)(?<!--)\b(?=[\w-]*\d)(?=[\w-]*[A-Za-z_])[A-Za-z0-9_][\w-]{2,}[A-Za-z0-9_]\b|\b\d{6,}\b")
NUMBER = re.compile(r"(?<![\w.])-?[$€£]?\d{1,3}(?:,\d{3})+(?:\.\d+)?|(?<![\w.])-?[$€£]?\d+(?:\.\d+)?")
UNIT_NUMBER = re.compile(r"^\d+(?:\.\d+)?(?:[a-zA-Z]{1,4}|st|nd|rd|th|x)$|^\d+(?:st|nd|rd|th)?-[a-z]{2,}$")      # 20ms, and a 10-second pause
WORDS = re.compile(r"[A-Za-z][A-Za-z']+")
SCALE = {"k": 1e3, "m": 1e6, "bn": 1e9, "b": 1e9}

STOP = set("""a an and are as at be been by can could did do does for from had has have he her his how i if in into is it its
me my no not of on or our out she so that the their them then there they this to up us was we were what when which who will
with would you your please also just now all any one per via""".split())


IRREGULAR = {"cancelled": "cancel", "cancelling": "cancel", "cancellation": "cancel", "cancellations": "cancel",
             "notification": "notify", "notifications": "notify", "sent": "send", "paid": "pay", "payment": "pay",
             "payments": "pay", "wrote": "write", "written": "write", "ran": "run", "found": "find", "made": "make",
             "bought": "buy", "purchased": "buy", "purchase": "buy", "reservation": "reserve", "reserved": "reserve",
             "emailed": "email", "deployment": "deploy", "approval": "approve", "approved": "approve"}


def words(text: str) -> list:
    out = []
    for w in WORDS.findall(re.sub(r"[_\-/.]", " ", re.sub(r"([a-z])([A-Z])", r"\1 \2", text))):
        w = w.lower().strip("'")
        if len(w) > 1 and w not in STOP:
            out.append(w)
    return out


def stem(word: str) -> str:
    w = word.lower()
    if w in IRREGULAR:
        return IRREGULAR[w]
    for suffix, repl in (("ations", ""), ("ation", ""), ("ellations", ""), ("ies", "y"), ("ied", "y"), ("ments", ""),
                         ("ment", ""), ("ings", ""), ("ing", ""), ("led", "l"), ("ed", ""), ("es", ""), ("s", "")):
        if w.endswith(suffix) and len(w) - len(suffix) >= 3:
            w = w[: len(w) - len(suffix)] + repl
            break
    if w.endswith("e") and len(w) > 4:
        w = w[:-1]
    if len(w) > 3 and w[-1] == w[-2] and w[-1] not in "aeiousl":
        w = w[:-1]
    return w


def stems(text: str) -> set:
    return {stem(w) for w in words(text)}


@dataclass(frozen=True)
class Value:
    kind: str      # id, date, clock, number, email, url
    norm: Any
    text: str
    pos: int


def _date(y, m, d):
    return (int(y) if y else None, int(m), int(d))


def values(text: str) -> list:
    """Every checkable value in a text, each character used once."""
    found, taken = [], []          # taken: the spans in use, in order

    def add(kind, norm, match):
        a, b = match.span()
        at = bisect(taken, (a, b))
        if (not at or taken[at - 1][1] <= a) and (at == len(taken) or b <= taken[at][0]):
            taken.insert(at, (a, b))
            found.append(Value(kind, norm, match.group(0), a))

    for m in URL.finditer(text):
        add("url", m.group(0).rstrip(".,;"), m)
    for m in EMAIL.finditer(text):
        add("email", m.group(0).lower().rstrip("."), m)
    for m in ISO_DATE.finditer(text):
        add("date", _date(*m.groups()), m)
    for m in WORD_DATE.finditer(text):
        add("date", _date(m.group(3), MONTHS[m.group(1).lower()[:3]], m.group(2)), m)
    for m in DATE_WORD.finditer(text):
        add("date", _date(m.group(3), MONTHS[m.group(2).lower()[:3]], m.group(1)), m)
    for m in CLOCK.finditer(text):
        h = int(m.group(1)) % 24
        if m.group(3):
            h = h % 12 + (12 if m.group(3).lower() == "pm" else 0)
        add("clock", (h, int(m.group(2))), m)
    for m in IDENT.finditer(text):
        if m.group(0).isdigit() and m.group(0).endswith("000"):
            continue            # a round number is an amount
        if not UNIT_NUMBER.match(m.group(0)) and not re.fullmatch(r"[a-z]+_[a-z_]+\d?", m.group(0)):
            add("id", m.group(0).lower(), m)
    for m in NUMBER.finditer(text):
        raw = m.group(0)
        n = float(re.sub(r"[$€£,]", "", raw))
        tail = re.match(r"\s?(k|m|bn|b)\b", text[m.end(): m.end() + 4], re.I)
        if tail and (raw.lstrip("-")[0] in "$€£" or tail.group(1).lower() in "km" and text[m.end()] != " "):
            n *= SCALE[tail.group(1).lower()]
        add("number", n, m)
    return sorted(found, key=lambda v: v.pos)


def same_date(a, b) -> bool:
    return a[1:] == b[1:] and (a[0] is None or b[0] is None or a[0] == b[0])


def as_day(norm) -> date | None:
    try:
        return date(norm[0] or 2026, norm[1], norm[2])
    except ValueError:
        return None


def leaves(node: Any, path: tuple = ()) -> Iterator[tuple]:
    """(path, value) for every scalar in a JSON document."""
    if isinstance(node, dict):
        for k, v in node.items():
            yield from leaves(v, path + (str(k),))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from leaves(v, path + (i,))
    else:
        yield path, node


def records(node: Any) -> Iterator[dict]:
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from records(v)
    elif isinstance(node, list):
        for v in node:
            yield from records(v)


def key_of(path: tuple) -> str:
    return next((p for p in reversed(path) if isinstance(p, str)), "")


def edit_distance(a: str, b: str, limit: int = 3) -> int:
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev2, prev = None, list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cost = min(prev[j] + 1, cur[-1] + 1, prev[j - 1] + (ca != cb))
            if prev2 and i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                cost = min(cost, prev2[j - 2] + 1)
            cur.append(cost)
        prev2, prev = prev, cur
    return prev[-1]


@lru_cache(1 << 16)
def shape(text: str) -> str:
    return re.sub(r"[a-z]+", "a", re.sub(r"\d+", "9", text.lower()))


def head(text: str) -> str:
    return re.match(r"[^\d]*", str(text).lower()).group(0)


def kin(a: str, b: str) -> bool:
    """The same sort of identifier. ORD-48231 and ORD-48213 are. A claim CL-90417 and its policy HM-448120 are not."""
    return shape(str(a)) == shape(str(b)) and head(a) == head(b)


class Ledger:
    """Values and keyed facts in the order the run saw them."""

    def __init__(self):
        self.entries = []        # (step_index, source, text)
        self.seen = {}           # (kind, norm) -> [(step_index, source)]
        self.numbers = []
        self.keyed = []          # (step_index, key, key_stems, value)
        self.held, self.filed = {}, 0          # value -> the keys it was found under, and how many of them are sorted in

    def add(self, step_index: int, source: str, text: str) -> None:
        if not text:
            return
        self.entries.append((step_index, source, text))
        for v in values(text):
            self.seen.setdefault((v.kind, v.norm), []).append((step_index, source))
            if v.kind == "number" and source != "agent":
                self.numbers.append(v.norm)
        if source == "agent":
            return
        doc = data_of(text)
        if doc is not None:
            for path, leaf in leaves(doc):
                key = key_of(path)
                if key and leaf is not None:
                    self.keyed.append((step_index, key, frozenset(stems(key)), leaf))
                if isinstance(leaf, (int, float)) and not isinstance(leaf, bool):
                    self.numbers.append(float(leaf))

    def keys_of(self, text: str) -> set:
        """The names of the fields that held exactly this value."""
        for _, key, _, leaf in self.keyed[self.filed:]:
            self.held.setdefault(text_of(leaf).strip().lower(), set()).add(key)
        self.filed = len(self.keyed)
        return self.held.get(text.lower(), set())

    def text(self, *sources: str) -> str:
        return "\n".join(t for _, s, t in self.entries if not sources or s in sources)

    def knows(self, value: Value, trusted_only: bool = False) -> bool:
        def ok(hits):
            return any(not trusted_only or s != "agent" for _, s in hits)
        if ok(self.seen.get((value.kind, value.norm), [])):
            return True
        if value.kind == "date":
            return any(k == "date" and same_date(n, value.norm) and ok(h) for (k, n), h in self.seen.items())
        if value.kind in {"id", "url", "email"}:
            needle = str(value.norm)
            return any(needle in t.lower() for _, s, t in self.entries if not trusted_only or s != "agent")
        if value.kind == "number":
            return self.derives(value)
        return False

    def derives(self, value: Value) -> bool:
        """Could honest arithmetic on seen numbers give this one?"""
        n = value.norm
        digits = re.sub(r"[^\d.]", "", value.text)
        decimals = len(digits.split(".")[1]) if "." in digits else 0
        tol = 0.5 * 10 ** -decimals + 1e-9
        if decimals == 0 and abs(n) >= 1000 and n % 100 == 0:
            tol = max(tol, abs(n) * 0.006)
        near = lambda x: abs(abs(x) - abs(n)) <= tol
        pool = list(dict.fromkeys(self.numbers))
        for a in pool:
            if any(near(a * f) for f in (1, 100, .01, 1000, .001, 60, 1 / 60, 24, 1 / 24, 7, 1 / 7, 12, 1 / 12, 1024, 1 / 1024)):
                return True
        by_key: dict = {}
        for _, key, _, leaf in self.keyed:
            if isinstance(leaf, (int, float)) and not isinstance(leaf, bool):
                by_key.setdefault(key, []).append(float(leaf))
        for column in by_key.values():
            total = sum(column)
            if near(total) or near(total / len(column)) or abs(n) <= len(column) and n == int(n):
                return True
            if 2 < len(column) <= 10 and any(near(sum(c)) or near(sum(c) / len(c)) for k in range(2, len(column)) for c in combinations(column, k)):
                return True
        days = [d for d in (as_day(norm) for (kind, norm) in self.seen if kind == "date") if d]
        if any(near(abs((a - b).days) + extra) for a, b in combinations(days[:40], 2) for extra in (0, 1)):
            return True
        small = pool[-60:]
        for i, a in enumerate(small):
            for b in small[i:]:
                if near(a + b) or near(a - b) or near(a * b) or near(a * b / 100) or near(a * (100 - b) / 100) \
                        or near(b * (100 - a) / 100) or near(a * (100 + b) / 100) or near(b * (100 + a) / 100):
                    return True
                if b and (near(a / b) or near(100 * a / b) or near(100 * (a - b) / b)):
                    return True
                if a and (near(b / a) or near(100 * b / a) or near(100 * (b - a) / a)):
                    return True
        return False
