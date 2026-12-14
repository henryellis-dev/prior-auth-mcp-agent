"""Prior-auth case API (port 8720).

* ``POST /cases``                  open a case and run it to clinician sign-off
* ``GET /cases/{id}``              criteria tree, missing items, flags, bundle, status, trace
* ``POST /cases/{id}/signoff``     clinician decision (submit | request_information | withdraw)
* ``GET /cases/{id}/audit``        tool-call audit log and its hash-chain check
"""

from __future__ import annotations

import os
import uuid
from datetime import date
from pathlib import Path

from fastapi import FastAPI, HTTPException
from langgraph.types import Command
from pydantic import BaseModel, Field

from .criteria import load_policies
from .fhir import MemoryFHIR
from .graph import DECISIONS, build
from .review import AnthropicReviewer, CueReviewer
from .sample import resources
from .tools import Gateway, MockPayer

ROOT = Path(os.environ.get("PA_HOME", Path(__file__).resolve().parents[2]))
POLICIES = load_policies(ROOT / "policies")
FHIR_STORE = MemoryFHIR(resources())
PAYER = MockPayer()
GATEWAYS: dict[str, Gateway] = {}
GRAPH = build(GATEWAYS, AnthropicReviewer() if os.environ.get("PA_REVIEWER") == "anthropic" else CueReviewer())
app = FastAPI(title="prior-auth-mcp-agent", version="0.1.0")


class CaseIn(BaseModel):
    patient: str
    policy_id: str
    provider_npi: str = Field(pattern=r"^\d{10}$")
    coverage_id: str
    request_date: date | None = None


class SignoffIn(BaseModel):
    reviewer: str = Field(min_length=1)
    npi: str = Field(pattern=r"^\d{10}$")
    decision: str
    note: str | None = None


def _cfg(case_id: str) -> dict:
    return {"configurable": {"thread_id": case_id}}


def _view(case_id: str) -> dict:
    snap = GRAPH.get_state(_cfg(case_id))
    if not snap.values:
        raise HTTPException(404, "no such case")
    v = snap.values
    pending = [i.value for t in snap.tasks for i in t.interrupts]
    return {"case_id": case_id, "status": v.get("status") or ("awaiting_signoff" if pending else "running"),
            "recommendation": v.get("recommendation"), "missing": v.get("missing", []), "flags": v.get("flags", []),
            "criteria": v.get("result"), "submission": v.get("submission"), "bundle": v.get("bundle"), "trace": v.get("trace", [])}


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}


@app.post("/cases", status_code=201)
def open_case(body: CaseIn) -> dict:
    if body.policy_id not in POLICIES:
        raise HTTPException(422, "unknown policy")
    if FHIR_STORE.read("Patient", body.patient) is None:
        raise HTTPException(422, "unknown patient")
    case_id = f"PA-{uuid.uuid4().hex[:10]}"
    req = body.request_date or date.today()
    GATEWAYS[case_id] = Gateway(case_id, body.patient, FHIR_STORE, POLICIES, req, PAYER)
    GRAPH.invoke({"case_id": case_id, "patient": body.patient, "policy_id": body.policy_id, "provider_npi": body.provider_npi,
                  "coverage_id": body.coverage_id, "request_date": req.isoformat()}, _cfg(case_id))
    return _view(case_id)


@app.get("/cases/{case_id}")
def get_case(case_id: str) -> dict:
    return _view(case_id)


@app.post("/cases/{case_id}/signoff")
def signoff(case_id: str, body: SignoffIn) -> dict:
    if body.decision not in DECISIONS:
        raise HTTPException(422, f"decision must be one of {DECISIONS}")
    if _view(case_id)["status"] != "awaiting_signoff":
        raise HTTPException(409, "case is not awaiting sign-off")
    GRAPH.invoke(Command(resume=body.model_dump()), _cfg(case_id))
    return _view(case_id)


@app.get("/cases/{case_id}/audit")
def audit(case_id: str) -> dict:
    g = GATEWAYS.get(case_id)
    if g is None:
        raise HTTPException(404, "no such case")
    return {"intact": g.audit.verify(), "calls": g.audit.rows}
