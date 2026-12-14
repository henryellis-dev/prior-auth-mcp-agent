"""Da Vinci PAS request bundle: a FHIR Claim with use = preauthorization and its supporting evidence.

The criteria results become ``supportingInfo`` entries that point at the FHIR resources (and quoted
notes) behind each met criterion, so the payer's reviewer sees the same evidence the clinician signed.
"""

from __future__ import annotations

import uuid
from datetime import date

from .criteria import Policy, Result


def _leaves(r: Result) -> list[Result]:
    return [r] if not r.children else [x for c in r.children for x in _leaves(c)]


def build(case_id: str, patient: dict, policy: Policy, result: Result, provider_npi: str, coverage_id: str, today: date) -> dict:
    claim_id = f"claim-{case_id}"
    support = []
    for i, leaf in enumerate((x for x in _leaves(result) if x.status == "met"), 1):
        info = {"sequence": i, "category": {"coding": [{"system": "http://hl7.org/us/davinci-pas/CodeSystem/PASTempCodes",
                                                        "code": "additionalInformation"}]},
                "code": {"text": leaf.description}, "valueString": leaf.detail[:500]}
        if leaf.evidence:
            info["valueReference"] = {"reference": leaf.evidence[0]}
        support.append(info)
    claim = {
        "resourceType": "Claim", "id": claim_id, "status": "active", "use": "preauthorization",
        "type": {"coding": [{"system": "http://terminology.hl7.org/CodeSystem/claim-type", "code": "professional"}]},
        "patient": {"reference": f"Patient/{patient['id']}"}, "created": today.isoformat(),
        "provider": {"identifier": {"system": "http://hl7.org/fhir/sid/us-npi", "value": provider_npi}},
        "insurer": {"display": policy.payer}, "priority": {"coding": [{"code": "normal"}]},
        "insurance": [{"sequence": 1, "focal": True, "coverage": {"reference": f"Coverage/{coverage_id}"}}],
        "supportingInfo": support,
        "item": [{"sequence": i, "productOrService": {"coding": [s]}, "informationSequence": [x["sequence"] for x in support]}
                 for i, s in enumerate(policy.services, 1)],
        "extension": [{"url": "urn:priorauth:policy", "valueString": f"{policy.id}@{policy.version}"}],
    }
    return {"resourceType": "Bundle", "id": str(uuid.uuid5(uuid.NAMESPACE_URL, claim_id)), "type": "collection",
            "entry": [{"fullUrl": f"urn:uuid:{claim_id}", "resource": claim}, {"fullUrl": f"Patient/{patient['id']}", "resource": patient}]}
