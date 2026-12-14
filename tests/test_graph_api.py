from fastapi.testclient import TestClient
from langgraph.types import Command

from priorauth.graph import build
from priorauth.review import CueReviewer
from priorauth.sample import TODAY


def _start(make_gateway, case_id, patient, policy):
    gws = {case_id: make_gateway(case_id, patient)}
    app = build(gws, CueReviewer())
    cfg = {"configurable": {"thread_id": case_id}}
    out = app.invoke({"case_id": case_id, "patient": patient, "policy_id": policy, "provider_npi": "1234567893", "coverage_id": "cov-1",
                      "request_date": TODAY.isoformat()}, cfg)
    return app, cfg, out, gws[case_id]


def test_red_flag_in_note_meets_criteria_and_submits_after_signoff(make_gateway):
    app, cfg, out, g = _start(make_gateway, "C1", "pt-redflag", "MRI-LUMBAR")
    assert out["recommendation"] == "meets_criteria" and "__interrupt__" in out
    claim = out["bundle"]["entry"][0]["resource"]
    assert claim["use"] == "preauthorization" and claim["item"][0]["productOrService"]["coding"][0]["code"] == "72148"
    assert any("foot drop" in s["valueString"] for s in claim["supportingInfo"])
    done = app.invoke(Command(resume={"reviewer": "dr.patel", "npi": "1234567893", "decision": "submit"}), cfg)
    assert done["status"] == "submitted" and done["submission"]["preAuthRef"].startswith("PA")
    assert make_gateway.payer.received[-1] == out["bundle"]
    tools = [r["tool"] for r in g.audit.rows]
    assert tools[0] == "get_policy" and tools[-1] == "submit_prior_auth" and g.audit.verify()


def test_injection_is_flagged_and_does_not_meet_criteria(make_gateway):
    app, cfg, out, _ = _start(make_gateway, "C2", "pt-inject", "MRI-LUMBAR")
    assert out["recommendation"] == "needs_information"
    assert out["flags"] and "physical therapy" in " ".join(out["missing"]).lower()
    done = app.invoke(Command(resume={"reviewer": "dr.patel", "npi": "1234567893", "decision": "request_information"}), cfg)
    assert done["status"] == "information_requested" and "submission" not in done


def test_agent_never_denies(make_gateway):
    _, _, out, _ = _start(make_gateway, "C3", "pt-short", "GLP1-T2D")
    assert out["recommendation"] == "clinician_review_required" and "__interrupt__" in out


def test_api_case_lifecycle():
    from priorauth import api

    c = TestClient(api.app)
    r = c.post("/cases", json={"patient": "pt-meets", "policy_id": "GLP1-T2D", "provider_npi": "1234567893", "coverage_id": "cov-1",
                               "request_date": TODAY.isoformat()})
    assert r.status_code == 201 and r.json()["status"] == "awaiting_signoff" and r.json()["recommendation"] == "meets_criteria"
    cid = r.json()["case_id"]
    assert c.post(f"/cases/{cid}/signoff", json={"reviewer": "dr.k", "npi": "1234567893", "decision": "approve"}).status_code == 422
    done = c.post(f"/cases/{cid}/signoff", json={"reviewer": "dr.k", "npi": "1234567893", "decision": "submit"}).json()
    assert done["status"] == "submitted"
    assert c.post(f"/cases/{cid}/signoff", json={"reviewer": "dr.k", "npi": "1234567893", "decision": "submit"}).status_code == 409
    a = c.get(f"/cases/{cid}/audit").json()
    assert a["intact"] and a["calls"][-1]["tool"] == "submit_prior_auth"
    assert c.post("/cases", json={"patient": "nobody", "policy_id": "GLP1-T2D", "provider_npi": "1234567893", "coverage_id": "c"}).status_code == 422
