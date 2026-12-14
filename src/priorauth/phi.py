"""Minimum-necessary PHI handling for model calls.

Before a note reaches a model, the patient's own identifiers (from the Patient resource: names, MRN,
phone, address, birth date) and pattern identifiers (phones, e-mails, SSNs, MRNs) are replaced with
tokens, and every calendar date becomes an offset from the request date ("[DATE -42d]"), so the model keeps
the clinical timeline without the dates. The token map never leaves this process; quotes are
re-identified only for the clinician reviewing the case.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime

_PATTERNS = {
    "SSN": re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    "EMAIL": re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"),
    "PHONE": re.compile(r"(?<!\d)(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}(?!\d)"),
    "MRN": re.compile(r"\bMRN[:#\s]*[A-Z]{0,3}\d{5,}\b", re.IGNORECASE),
}
_DATES = (
    (re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b"), lambda m: date(int(m[1]), int(m[2]), int(m[3]))),
    (re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b"), lambda m: date(int(m[3]), int(m[1]), int(m[2]))),
    (re.compile(r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},\s+\d{4}\b"),
     lambda m: datetime.strptime(re.sub(r"[a-z]*\.?\s+", " ", m[0], count=1), "%b %d, %Y").date()),
)


@dataclass
class Redaction:
    text: str
    mapping: dict[str, str] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)

    def reidentify(self, text: str) -> str:
        for token, original in sorted(self.mapping.items(), key=lambda kv: -len(kv[0])):
            text = text.replace(token, original)
        return text


def identifiers(patient: dict) -> dict[str, list[str]]:
    names = [n for nm in patient.get("name", []) for n in [*nm.get("given", []), nm.get("family", "")] if n]
    return {
        "NAME": names,
        "MRN": [i["value"] for i in patient.get("identifier", []) if i.get("value")],
        "PHONE": [t["value"] for t in patient.get("telecom", []) if t.get("system") == "phone"],
        "ADDRESS": [ln for a in patient.get("address", []) for ln in a.get("line", [])],
    }


def redact(text: str, patient: dict, ref: date) -> Redaction:
    out, mapping, counts = text, {}, {}

    def token(kind: str, original: str) -> str:
        counts[kind] = counts.get(kind, 0) + 1
        t = f"[{kind}_{counts[kind]}]"
        mapping[t] = original
        return t

    for kind, values in identifiers(patient).items():
        for v in sorted(set(values), key=len, reverse=True):
            if len(v) >= 2:
                out = re.sub(rf"(?<!\w){re.escape(v)}(?!\w)", lambda m, k=kind: token(k, m[0]), out, flags=re.IGNORECASE)
    for rx, parse in _DATES:
        def sub(m: re.Match, parse=parse) -> str:
            try:
                d = parse(m)
            except ValueError:
                return token("DATE", m[0])
            t = f"[DATE {(d - ref).days:+d}d]"
            mapping[t] = m[0]
            counts["DATE"] = counts.get("DATE", 0) + 1
            return t
        out = rx.sub(sub, out)
    for kind, rx in _PATTERNS.items():
        out = rx.sub(lambda m, k=kind: token(k, m[0]), out)
    return Redaction(out, mapping, counts)
