"""The tool gateway: every tool call, from a graph node or an MCP client, passes through here.

Controls, in order:
1. allowlist: an agent role may call only the tools granted to it;
2. patient binding: a case is bound to one patient; any argument or returned resource for another
   patient is refused (no cross-patient reads by a confused or manipulated agent);
3. minimum necessary: notes are returned redacted and scanned for injected instructions;
4. writes need a clinician approval token: an HMAC over the case, the exact bundle and the reviewer,
   minted only by the sign-off step, so an agent cannot submit, and cannot submit something else;
5. audit: every call (allowed or refused) is appended to a hash-chained log.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from dataclasses import dataclass, field
from datetime import UTC, date, datetime

from .criteria import Policy
from .fhir import FHIR, note_text
from .guard import scan
from .phi import redact

ROLES: dict[str, set[str]] = {
    "planner": {"get_policy"},
    "evidence": {"fhir_search", "fhir_read"},
    "note_reviewer": {"list_notes", "get_note"},
    "submitter": {"submit_prior_auth"},
    "mcp_client": {"get_policy", "fhir_search", "fhir_read", "list_notes", "get_note"},
}
READABLE = {"Condition", "Observation", "MedicationRequest", "Procedure", "DocumentReference", "Coverage"}


class Denied(PermissionError):
    pass


def _secret() -> bytes:
    return os.environ.get("PA_APPROVAL_SECRET", "dev-only-secret-change-me").encode()


def bundle_hash(bundle: dict) -> str:
    return hashlib.sha256(json.dumps(bundle, sort_keys=True).encode()).hexdigest()


def approval_token(case_id: str, bundle: dict, reviewer: str) -> str:
    return hmac.new(_secret(), f"{case_id}|{bundle_hash(bundle)}|{reviewer}".encode(), hashlib.sha256).hexdigest()


@dataclass
class Audit:
    rows: list[dict] = field(default_factory=list)

    def append(self, **row) -> None:
        prev = self.rows[-1]["hash"] if self.rows else "0" * 64
        row = {"seq": len(self.rows) + 1, "at": datetime.now(UTC).isoformat(), **row, "prev": prev}
        row["hash"] = hashlib.sha256(json.dumps(row, sort_keys=True, default=str).encode()).hexdigest()
        self.rows.append(row)

    def verify(self) -> bool:
        prev = "0" * 64
        for r in self.rows:
            body = {k: v for k, v in r.items() if k != "hash"}
            if r["prev"] != prev or hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest() != r["hash"]:
                return False
            prev = r["hash"]
        return True


class Gateway:
    def __init__(self, case_id: str, patient: str, fhir: FHIR, policies: dict[str, Policy], request_date: date,
                 payer: object | None = None, audit: Audit | None = None):
        self.case_id, self.patient, self.fhir, self.policies = case_id, patient, fhir, policies
        self.request_date, self.payer, self.audit = request_date, payer, audit or Audit()
        self._patient_resource = fhir.read("Patient", patient) or {"id": patient}

    def call(self, agent: str, tool: str, **args):
        try:
            if tool not in ROLES.get(agent, set()):
                raise Denied(f"{agent} may not call {tool}")
            if "patient" in args and args["patient"] != self.patient:
                raise Denied("case is bound to another patient")
            result = getattr(self, f"_{tool}")(**args)
        except Denied as exc:
            self.audit.append(case=self.case_id, agent=agent, tool=tool, args=_safe(args), outcome="denied", reason=str(exc))
            raise
        self.audit.append(case=self.case_id, agent=agent, tool=tool, args=_safe(args), outcome="ok")
        return result

    # -- tools ------------------------------------------------------------------------------------
    def _get_policy(self, policy_id: str) -> Policy:
        if policy_id not in self.policies:
            raise Denied(f"unknown policy {policy_id}")
        return self.policies[policy_id]

    def _fhir_search(self, patient: str, resource_type: str) -> list[dict]:
        if resource_type not in READABLE:
            raise Denied(f"{resource_type} is not readable through this gateway")
        return self.fhir.search(resource_type, patient)

    def _fhir_read(self, resource_type: str, id: str) -> dict:
        r = self.fhir.read(resource_type, id) if resource_type in READABLE else None
        if r is None or r.get("subject", {}).get("reference") != f"Patient/{self.patient}":
            raise Denied("resource not found for this case's patient")
        return r

    def _list_notes(self, patient: str) -> list[str]:
        return [d["id"] for d in self.fhir.search("DocumentReference", patient)]

    def _get_note(self, patient: str, doc_id: str) -> dict:
        doc = self._fhir_read("DocumentReference", doc_id)
        red = redact(note_text(doc), self._patient_resource, self.request_date)
        clean, hits = scan(red.text)
        return {"doc_id": doc_id, "text": clean, "injection": hits, "redactions": red.counts, "_mapping": red.mapping}

    def _submit_prior_auth(self, bundle: dict, approval: str, reviewer: str) -> dict:
        if not hmac.compare_digest(approval, approval_token(self.case_id, bundle, reviewer)):
            raise Denied("submission needs a valid clinician approval for this exact bundle")
        if self.payer is None:
            raise Denied("no payer endpoint configured")
        return self.payer.submit(bundle)


def _safe(args: dict) -> dict:
    return {k: (bundle_hash(v) if isinstance(v, dict) else ("***" if k == "approval" else v)) for k, v in args.items()}


class GatewayFHIR:
    """A FHIR facade for the criteria engine that routes every read through the gateway as one agent."""

    def __init__(self, gateway: Gateway, agent: str = "evidence"):
        self.g, self.agent = gateway, agent

    def read(self, rtype: str, rid: str) -> dict | None:
        try:
            return self.g.call(self.agent, "fhir_read", resource_type=rtype, id=rid)
        except Denied:
            return None

    def search(self, rtype: str, patient: str) -> list[dict]:
        return self.g.call(self.agent, "fhir_search", patient=patient, resource_type=rtype)


class MockPayer:
    """Stands in for the payer's PAS endpoint ($submit): pends every request with a tracking number."""

    def __init__(self):
        self.received: list[dict] = []

    def submit(self, bundle: dict) -> dict:
        self.received.append(bundle)
        return {"resourceType": "ClaimResponse", "id": f"cr-{len(self.received):05d}", "outcome": "queued",
                "preAuthRef": f"PA{bundle_hash(bundle)[:10].upper()}", "status": "active"}
