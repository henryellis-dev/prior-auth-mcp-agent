"""FHIR R4 access behind one small interface.

``MemoryFHIR`` holds bundles in memory (tests, demos); ``HttpFHIR`` talks to a FHIR server with a SMART
backend token. Both return plain resource dicts, and both only support the reads the agents need: the tool
layer, not the agent, decides which of these a given agent may call and for which patient.
"""

from __future__ import annotations

import base64
from datetime import date, datetime
from typing import Protocol


class FHIR(Protocol):
    def read(self, rtype: str, rid: str) -> dict | None: ...

    def search(self, rtype: str, patient: str) -> list[dict]: ...


class MemoryFHIR:
    def __init__(self, resources: list[dict]):
        self.by_key = {(r["resourceType"], r["id"]): r for r in resources}

    def read(self, rtype: str, rid: str) -> dict | None:
        return self.by_key.get((rtype, rid))

    def search(self, rtype: str, patient: str) -> list[dict]:
        ref = f"Patient/{patient}"
        return [r for (t, _), r in self.by_key.items() if t == rtype and r.get("subject", {}).get("reference") == ref]


class HttpFHIR:
    def __init__(self, base_url: str, token: str, timeout: float = 20.0):
        import httpx

        self.client = httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout,
                                   headers={"Authorization": f"Bearer {token}", "Accept": "application/fhir+json"})

    def read(self, rtype: str, rid: str) -> dict | None:
        r = self.client.get(f"/{rtype}/{rid}")
        return r.json() if r.status_code == 200 else None

    def search(self, rtype: str, patient: str) -> list[dict]:
        out, url, params = [], f"/{rtype}", {"patient": patient, "_count": 200}
        while url:
            b = self.client.get(url, params=params).raise_for_status().json()
            out += [e["resource"] for e in b.get("entry", [])]
            url, params = next((ln["url"] for ln in b.get("link", []) if ln["relation"] == "next"), None), None
        return out


# -- helpers over resources ------------------------------------------------------------------------
def codes(resource: dict, field: str = "code") -> list[tuple[str, str]]:
    cc = resource.get(field) or resource.get("medicationCodeableConcept") or {}
    return [(c.get("system", ""), c.get("code", "")) for c in cc.get("coding", [])]


def display(resource: dict, field: str = "code") -> str:
    cc = resource.get(field) or resource.get("medicationCodeableConcept") or {}
    return cc.get("text") or next((c.get("display", "") for c in cc.get("coding", [])), "")


def when(resource: dict) -> date | None:
    for k in ("effectiveDateTime", "onsetDateTime", "authoredOn", "performedDateTime", "recordedDate", "date"):
        if v := resource.get(k):
            return datetime.fromisoformat(v.replace("Z", "+00:00")).date() if "T" in v else date.fromisoformat(v[:10])
    for per in (resource.get("performedPeriod"), resource.get("dispenseRequest", {}).get("validityPeriod")):
        if per and per.get("start"):
            return date.fromisoformat(per["start"][:10])
    return None


def period(resource: dict) -> tuple[date | None, date | None]:
    p = resource.get("dispenseRequest", {}).get("validityPeriod") or resource.get("performedPeriod") or {}
    s, e = p.get("start"), p.get("end")
    return (date.fromisoformat(s[:10]) if s else when(resource), date.fromisoformat(e[:10]) if e else None)


def note_text(doc: dict) -> str:
    for c in doc.get("content", []):
        a = c.get("attachment", {})
        if "data" in a:
            return base64.b64decode(a["data"]).decode()
    return ""
