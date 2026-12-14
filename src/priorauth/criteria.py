"""Payer medical-policy criteria as data, evaluated against FHIR evidence.

A policy (``policies/*.yaml``) is a tree of criteria:

* ``condition``          an active Condition with an ICD-10 code under any listed prefix
* ``observation``        latest Observation for a LOINC code compared with a threshold, within N days
* ``medication_trial``   a MedicationRequest for any listed drug lasting at least N days, or a documented
                         contraindication (a Condition with a listed code), within a lookback
* ``procedure``          a Procedure with a listed code (or text) within N days
* ``note_evidence``      something only stated in clinical notes (e.g. "progressive neurological deficit");
                         answered by the note reviewer with a verbatim quote, never by the structured engine
* ``all_of`` / ``any_of`` combinators

Each leaf returns ``met``, ``not_met`` or ``insufficient`` (no data to decide) and the FHIR references
behind the answer. ``insufficient`` is not ``not_met``: missing data becomes a request for information,
not a denial.
"""

from __future__ import annotations

import operator
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from pathlib import Path

import yaml

from .fhir import FHIR, codes, display, period, when

OPS = {">=": operator.ge, ">": operator.gt, "<=": operator.le, "<": operator.lt, "==": operator.eq}


@dataclass
class Result:
    id: str
    kind: str
    description: str
    status: str               # met | not_met | insufficient | pending_review
    evidence: list[str] = field(default_factory=list)
    detail: str = ""
    children: list[Result] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class Policy:
    id: str
    title: str
    payer: str
    services: list[dict]
    criteria: dict
    version: str

    @classmethod
    def load(cls, path: Path) -> Policy:
        d = yaml.safe_load(path.read_text())
        return cls(d["id"], d["title"], d["payer"], d["services"], d["criteria"], str(d["version"]))


def load_policies(folder: Path) -> dict[str, Policy]:
    return {p.id: p for p in map(Policy.load, sorted(folder.glob("*.yaml")))}


def _icd(resource: dict) -> list[str]:
    return [c for s, c in codes(resource) if "icd-10" in s.lower() or not s]


def _active(cond: dict) -> bool:
    status = {c.get("code") for c in cond.get("clinicalStatus", {}).get("coding", [])}
    return not status or bool(status & {"active", "recurrence", "relapse"})


def evaluate(node: dict, fhir: FHIR, patient: str, today: date, notes: dict[str, Result] | None = None) -> Result:
    kind, cid, desc = node["type"], node["id"], node.get("description", node["id"])
    if kind in ("all_of", "any_of"):
        kids = [evaluate(c, fhir, patient, today, notes) for c in node["criteria"]]
        st = [k.status for k in kids]
        if kind == "all_of":
            status = "not_met" if "not_met" in st else "met" if all(s == "met" for s in st) else \
                "pending_review" if "pending_review" in st else "insufficient"
        else:
            status = "met" if "met" in st else "pending_review" if "pending_review" in st else \
                "insufficient" if "insufficient" in st else "not_met"
        return Result(cid, kind, desc, status, children=kids)

    if kind == "condition":
        hits = [c for c in fhir.search("Condition", patient) if _active(c) and any(x.startswith(tuple(node["icd10"])) for x in _icd(c))]
        return Result(cid, kind, desc, "met" if hits else "not_met", [f"Condition/{c['id']}" for c in hits],
                      "; ".join(f"{display(c)} ({', '.join(_icd(c))})" for c in hits))

    if kind == "observation":
        since = today - timedelta(days=node.get("within_days", 365))
        obs = [o for o in fhir.search("Observation", patient) if node["loinc"] in [c for _, c in codes(o)] and (when(o) or date.min) >= since
               and "valueQuantity" in o]
        if not obs:
            return Result(cid, kind, desc, "insufficient", detail=f"no {node['loinc']} result since {since}")
        latest = max(obs, key=lambda o: when(o))
        v = float(latest["valueQuantity"]["value"])
        ok = OPS[node["op"]](v, float(node["value"]))
        return Result(cid, kind, desc, "met" if ok else "not_met", [f"Observation/{latest['id']}"],
                      f"{v} {latest['valueQuantity'].get('unit', '')} on {when(latest)}")

    if kind == "medication_trial":
        since = today - timedelta(days=node.get("lookback_days", 730))
        names = [n.lower() for n in node["drugs"]]
        trials = []
        for m in fhir.search("MedicationRequest", patient):
            if not any(n in display(m, "medicationCodeableConcept").lower() for n in names):
                continue
            start, end = period(m)
            if start is None or (end or today) < since:
                continue
            trials.append((m, ((end or today) - start).days))
        long_enough = [(m, d) for m, d in trials if d >= node["min_days"]]
        if long_enough:
            m, d = max(long_enough, key=lambda x: x[1])
            return Result(cid, kind, desc, "met", [f"MedicationRequest/{m['id']}"], f"{display(m, 'medicationCodeableConcept')} for {d} days")
        contra = [c for c in fhir.search("Condition", patient) if any(x.startswith(tuple(node.get("contraindication_icd10", ["~"])))
                                                                        for x in _icd(c))]
        if contra:
            return Result(cid, kind, desc, "met", [f"Condition/{c['id']}" for c in contra], f"contraindication documented: {display(contra[0])}")
        if trials:
            m, d = max(trials, key=lambda x: x[1])
            return Result(cid, kind, desc, "not_met", [f"MedicationRequest/{m['id']}"], f"only {d} of {node['min_days']} days")
        return Result(cid, kind, desc, "insufficient", detail="no trial of " + ", ".join(node["drugs"]) + " found")

    if kind == "procedure":
        since = today - timedelta(days=node.get("within_days", 365))
        wanted = {str(c) for c in node.get("codes", [])}
        text = [t.lower() for t in node.get("text", [])]
        hits = [p for p in fhir.search("Procedure", patient) if (when(p) or date.min) >= since and
                ({c for _, c in codes(p)} & wanted or any(t in display(p).lower() for t in text))]
        if hits and node.get("min_days"):
            spans = [((e or today) - s).days for s, e in map(period, hits) if s]
            if max(spans, default=0) < node["min_days"]:
                return Result(cid, kind, desc, "not_met", [f"Procedure/{p['id']}" for p in hits], f"longest course {max(spans, default=0)} days")
        return Result(cid, kind, desc, "met" if hits else "insufficient", [f"Procedure/{p['id']}" for p in hits],
                      "; ".join(display(p) for p in hits) or "no matching procedure")

    if kind == "note_evidence":
        return (notes or {}).get(cid) or Result(cid, kind, desc, "pending_review", detail="awaiting note review")
    raise ValueError(f"unknown criterion type {kind}")


def note_criteria(node: dict) -> list[dict]:
    if node["type"] == "note_evidence":
        return [node]
    return [n for c in node.get("criteria", []) for n in note_criteria(c)]


def missing_items(r: Result) -> list[str]:
    """What the provider would need to send: leaves that are insufficient or not met under a failing branch."""
    if not r.children:
        return [f"{r.description}: {r.detail or r.status}"] if r.status in ("insufficient", "not_met") else []
    if r.status == "met":
        return []
    return [m for c in r.children for m in missing_items(c)]
