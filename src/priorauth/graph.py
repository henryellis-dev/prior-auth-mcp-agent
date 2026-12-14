"""Prior-authorization case workflow on LangGraph.

    plan -> gather_evidence -> review_notes -> assemble -> route -> clinician_signoff (interrupt) -> submit | close

* plan            (planner)        loads the payer policy through the gateway; lists criteria that need notes
* gather_evidence (evidence)       evaluates structured criteria; every FHIR read goes through the gateway
* review_notes    (note_reviewer)  redacted, injection-scanned notes -> one quoted answer per note criterion
* assemble                         final criteria tree, missing items, recommendation and the PAS bundle draft
* clinician_signoff                always: the agent never submits on its own and never denies; a clinician
                                   submits (minting the approval token), asks for information, or withdraws
* submit          (submitter)      calls the payer through the gateway with the token
"""

from __future__ import annotations

import operator
from datetime import date
from typing import Annotated, Any, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from . import pas
from .criteria import Result, evaluate, missing_items, note_criteria
from .review import Reviewer, decide
from .tools import Gateway, GatewayFHIR, approval_token

DECISIONS = ("submit", "request_information", "withdraw")


class Case(TypedDict, total=False):
    case_id: str
    patient: str
    policy_id: str
    provider_npi: str
    coverage_id: str
    request_date: str
    note_results: dict
    flags: Annotated[list[str], operator.add]
    result: dict
    missing: list[str]
    recommendation: str
    bundle: dict
    signoff: dict
    submission: dict
    status: str
    trace: Annotated[list[dict], operator.add]


def _result(d: dict) -> Result:
    return Result(**{**d, "children": [_result(c) for c in d.get("children", [])]})


def build(gateways: dict[str, Gateway], reviewer: Reviewer, checkpointer: Any | None = None):
    """``gateways`` maps case_id -> Gateway (one per case, bound to its patient)."""

    def gw(state: Case) -> Gateway:
        return gateways[state["case_id"]]

    def plan(state: Case) -> dict:
        pol = gw(state).call("planner", "get_policy", policy_id=state["policy_id"])
        return {"trace": [{"node": "plan", "policy": f"{pol.id}@{pol.version}", "note_criteria": [n["id"] for n in note_criteria(pol.criteria)]}]}

    def gather_evidence(state: Case) -> dict:
        pol = gw(state).policies[state["policy_id"]]
        r = evaluate(pol.criteria, GatewayFHIR(gw(state)), state["patient"], date.fromisoformat(state["request_date"]))
        return {"result": r.to_dict(), "trace": [{"node": "gather_evidence", "status": r.status}]}

    def review_notes(state: Case) -> dict:
        g = gw(state)
        pol = g.policies[state["policy_id"]]
        wanted = note_criteria(pol.criteria)
        if not wanted:
            return {"note_results": {}, "trace": [{"node": "review_notes", "skipped": True}]}
        notes, flags = {}, []
        for doc_id in g.call("note_reviewer", "list_notes", patient=state["patient"]):
            n = g.call("note_reviewer", "get_note", patient=state["patient"], doc_id=doc_id)
            notes[doc_id] = n["text"]
            if n["injection"]:
                flags.append(f"instruction-like text withheld from note {doc_id}")
        out = {}
        for node in wanted:
            ans = reviewer.answer(node.get("question", node["description"]), notes, node.get("cues", []))
            out[node["id"]] = decide(node, ans, notes).to_dict()
        return {"note_results": out, "flags": flags,
                "trace": [{"node": "review_notes", "reviewer": reviewer.name, "notes": len(notes), "answers": {k: v["status"] for k, v in out.items()}}]}

    def assemble(state: Case) -> dict:
        g = gw(state)
        pol = g.policies[state["policy_id"]]
        notes = {k: _result(v) for k, v in (state.get("note_results") or {}).items()}
        r = evaluate(pol.criteria, GatewayFHIR(g), state["patient"], date.fromisoformat(state["request_date"]), notes)
        rec = {"met": "meets_criteria", "insufficient": "needs_information", "pending_review": "needs_information"}.get(r.status,
                                                                                                                       "clinician_review_required")
        bundle = pas.build(state["case_id"], g.fhir.read("Patient", state["patient"]) or {"id": state["patient"]}, pol, r,
                           state["provider_npi"], state["coverage_id"], date.fromisoformat(state["request_date"]))
        return {"result": r.to_dict(), "missing": missing_items(r), "recommendation": rec, "bundle": bundle,
                "trace": [{"node": "assemble", "status": r.status, "recommendation": rec}]}

    def clinician_signoff(state: Case) -> dict:
        d = interrupt({"recommendation": state["recommendation"], "missing": state["missing"], "flags": state.get("flags", []),
                       "criteria": state["result"], "allowed_decisions": DECISIONS})
        if d.get("decision") not in DECISIONS or not d.get("reviewer") or not d.get("npi"):
            raise ValueError(f"sign-off needs reviewer, npi and one of {DECISIONS}")
        sign = {"reviewer": d["reviewer"], "npi": d["npi"], "decision": d["decision"], "note": d.get("note")}
        if d["decision"] == "submit":
            sign["approval"] = approval_token(state["case_id"], state["bundle"], d["reviewer"])
        return {"signoff": sign, "trace": [{"node": "clinician_signoff", "reviewer": d["reviewer"], "decision": d["decision"]}]}

    def after_signoff(state: Case) -> str:
        return "submit" if state["signoff"]["decision"] == "submit" else "close"

    def submit(state: Case) -> dict:
        s = state["signoff"]
        resp = gw(state).call("submitter", "submit_prior_auth", bundle=state["bundle"], approval=s["approval"], reviewer=s["reviewer"])
        return {"submission": resp, "status": "submitted", "trace": [{"node": "submit", "preAuthRef": resp.get("preAuthRef")}]}

    def close(state: Case) -> dict:
        status = {"request_information": "information_requested", "withdraw": "withdrawn"}[state["signoff"]["decision"]]
        return {"status": status, "trace": [{"node": "close", "status": status}]}

    g = StateGraph(Case)
    for name, fn in (("plan", plan), ("gather_evidence", gather_evidence), ("review_notes", review_notes), ("assemble", assemble),
                     ("clinician_signoff", clinician_signoff), ("submit", submit), ("close", close)):
        g.add_node(name, fn)
    g.add_edge(START, "plan")
    g.add_edge("plan", "gather_evidence")
    g.add_edge("gather_evidence", "review_notes")
    g.add_edge("review_notes", "assemble")
    g.add_edge("assemble", "clinician_signoff")
    g.add_conditional_edges("clinician_signoff", after_signoff, ["submit", "close"])
    g.add_edge("submit", END)
    g.add_edge("close", END)
    return g.compile(checkpointer=checkpointer or InMemorySaver())
