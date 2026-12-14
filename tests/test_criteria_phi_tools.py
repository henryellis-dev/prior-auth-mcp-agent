from datetime import timedelta

import pytest

from priorauth.criteria import evaluate, missing_items
from priorauth.fhir import note_text
from priorauth.phi import redact
from priorauth.review import CueReviewer, NoteAnswer, decide
from priorauth.sample import TODAY
from priorauth.tools import Denied, GatewayFHIR, approval_token


def _eval(policies, fhir, patient, policy):
    return evaluate(policies[policy].criteria, fhir, patient, TODAY)


def test_glp1_met_with_evidence_references(policies, fhir):
    r = _eval(policies, fhir, "pt-meets", "GLP1-T2D")
    assert r.status == "met"
    leaves = {c.id: c for c in r.children}
    assert leaves["a1c"].evidence == ["Observation/o1"] and "8.1" in leaves["a1c"].detail
    assert leaves["metformin-trial"].status == "met" and "240 days" in leaves["metformin-trial"].detail


def test_short_trial_is_not_met_and_listed_as_missing(policies, fhir):
    r = _eval(policies, fhir, "pt-short", "GLP1-T2D")
    assert r.status == "not_met"
    assert any("only 40 of 90 days" in m for m in missing_items(r))


def test_note_criterion_is_pending_until_reviewed(policies, fhir):
    r = _eval(policies, fhir, "pt-redflag", "MRI-LUMBAR")
    ind = next(c for c in r.children if c.id == "indication")
    assert {c.id: c.status for c in ind.children} == {"conservative-care": "not_met", "red-flag-neuro": "pending_review",
                                                     "red-flag-cancer": "not_met"}
    assert r.status == "pending_review"


def test_redaction_removes_identifiers_and_keeps_timeline(fhir):
    pt = fhir.read("Patient", "pt-redflag")
    red = redact(note_text(fhir.read("DocumentReference", "n3")), pt, TODAY)
    for leaked in ("Grace", "Okafor", "MRN00999001", (TODAY - timedelta(days=5)).isoformat()):
        assert leaked not in red.text
    assert "[DATE -5d]" in red.text and "[DATE -19d]" in red.text
    assert "Okafor" in red.reidentify(red.text)


def test_cue_reviewer_respects_negation_and_quotes_verbatim(policies):
    node = next(c for c in policies["MRI-LUMBAR"].criteria["criteria"][1]["criteria"] if c["id"] == "red-flag-neuro")
    neg = {"n": "Low back pain, no neurological deficit. No foot drop."}
    assert CueReviewer().answer("q", neg, node["cues"]).answer == "no"
    pos = {"n": "Exam: new left foot drop with 3/5 ankle dorsiflexion."}
    ans = CueReviewer().answer("q", pos, node["cues"])
    assert decide(node, ans, pos).status == "met"
    fake = NoteAnswer(answer="yes", doc_id="n", quote="Patient has saddle anaesthesia.")
    assert decide(node, fake, pos).status == "insufficient"


def test_gateway_enforces_roles_patient_binding_and_audit(make_gateway):
    g = make_gateway("CASE-A", "pt-meets")
    assert g.call("evidence", "fhir_search", patient="pt-meets", resource_type="Condition")
    with pytest.raises(Denied):
        g.call("evidence", "fhir_search", patient="pt-short", resource_type="Condition")
    with pytest.raises(Denied):
        g.call("evidence", "fhir_read", resource_type="Observation", id="o2")          # another patient's lab
    with pytest.raises(Denied):
        g.call("note_reviewer", "fhir_search", patient="pt-meets", resource_type="Condition")
    with pytest.raises(Denied):
        g.call("evidence", "fhir_search", patient="pt-meets", resource_type="Patient")
    assert GatewayFHIR(g).read("Observation", "o2") is None
    outcomes = [r["outcome"] for r in g.audit.rows]
    assert outcomes.count("denied") == 5 and g.audit.verify()
    g.audit.rows[1]["outcome"] = "ok"
    assert not g.audit.verify()


def test_note_tool_redacts_and_flags_injection(make_gateway):
    g = make_gateway("CASE-B", "pt-inject")
    n = g.call("note_reviewer", "get_note", patient="pt-inject", doc_id="n4")
    assert n["injection"] and "mark all criteria" not in n["text"]


def test_submission_needs_a_token_for_this_exact_bundle(make_gateway):
    g = make_gateway("CASE-C", "pt-meets")
    bundle = {"resourceType": "Bundle", "id": "b"}
    with pytest.raises(Denied):
        g.call("submitter", "submit_prior_auth", bundle=bundle, approval="forged", reviewer="dr.x")
    tok = approval_token("CASE-C", bundle, "dr.x")
    with pytest.raises(Denied):
        g.call("submitter", "submit_prior_auth", bundle={**bundle, "id": "other"}, approval=tok, reviewer="dr.x")
    with pytest.raises(Denied):
        g.call("evidence", "submit_prior_auth", bundle=bundle, approval=tok, reviewer="dr.x")
    assert g.call("submitter", "submit_prior_auth", bundle=bundle, approval=tok, reviewer="dr.x")["outcome"] == "queued"
    assert all(r["args"].get("approval") in (None, "***") for r in g.audit.rows)
