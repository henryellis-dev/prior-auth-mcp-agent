# 0003: Every case stops for a clinician; the agent never denies

Status: accepted

## Context

Prior authorization decisions affect access to care. Adverse medical-necessity determinations are expected to be made by qualified clinicians, and an automated "does not meet criteria" is both a safety and a compliance risk. Submitting a request also creates a record with the payer.

## Decision

- All cases end at a LangGraph `interrupt` with the recommendation (`meets_criteria`, `needs_information` or `clinician_review_required`), the missing items, the flags and the evidence tree.
- Resuming requires a reviewer name, an NPI and one of `submit`, `request_information` or `withdraw`.
- `submit` mints the approval token for the exact PAS bundle shown to the reviewer.

## Consequences

- Throughput depends on clinician time. The agent's value is a pre-assembled, evidence-linked packet and a precise list of missing items, so the review takes minutes, not a chart search.
