# 0002: The LLM answers only note questions, and only with verbatim quotes

Status: accepted

## Context

Most prior-auth criteria are structured: a diagnosis code, a lab value with a date, a medication with a start and end. A model is not needed to read those, and it is less reliable at it than code. Some criteria exist only in narrative, such as "progressive neurological deficit". Notes carry the most PHI and are also the easiest place to plant instructions.

## Decision

- Structured criteria are evaluated by a deterministic engine over FHIR. The model never sees them.
- For `note_evidence` criteria, the model receives notes that have been redacted (identifiers as tokens, dates as offsets) and scanned for injected instructions. It must answer with a quote and a note id.
- A "yes" counts only if the quote is verbatim in that note. "No" and "unclear" mean `insufficient`, never `not_met`.

## Consequences

- A hallucinated or injected finding cannot meet a criterion, because it has no verbatim source.
- Recall depends on the model finding the right sentence. Misses surface as missing items for the clinician, which is the safe direction.
