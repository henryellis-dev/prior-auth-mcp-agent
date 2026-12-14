# prior-auth-mcp-agent

A prior authorization agent. It checks a patient's FHIR record and clinical notes against the payer's policy criteria, assembles the evidence into a Da Vinci PAS request, and stops for a clinician to sign off before anything is submitted.

The same tools are available to any MCP client through a gateway. The gateway enforces:
- which agent role may call which tool;
- that a case only touches its own patient;
- PHI redaction of notes;
- prompt-injection scanning;
- clinician approval for writes;
- a hash-chained audit log of every call.

```
plan ─► gather_evidence ─► review_notes ─► assemble ─► clinician_signoff (interrupt) ─┬─► submit (payer PAS)
 │            │                  │             │                                       └─► close (request info / withdraw)
 policy    FHIR reads       redacted notes   criteria tree, missing items, PAS bundle
 (planner)  (evidence)      (note_reviewer)
                  ╰──────────── every call through the Gateway: role allowlist · patient binding · audit ────────────╯
```

## Policy criteria are data

Payer policies (`policies/*.yaml`) are trees of typed criteria:

| criterion | evaluated against |
|---|---|
| `condition` | active Conditions under ICD-10 prefixes |
| `observation` | latest LOINC result compared with a threshold within N days |
| `medication_trial` | MedicationRequest lasting ≥ N days, or a documented contraindication |
| `procedure` | procedure codes or text within N days, with a minimum course length |
| `note_evidence` | only stated in notes; answered by the note reviewer with a verbatim quote |
| `all_of` / `any_of` | combinators |

Each leaf is `met`, `not_met`, `insufficient` or `pending_review`, with the FHIR references behind it.
- `insufficient` (no data) becomes a list of missing items to request. It is never a denial.
- The structured engine never guesses at narrative criteria.

## Where the LLM is used, and how it is contained

The model is used for one job: answering a policy question from clinical notes. Those answers are checked before they count:

1. **Minimum necessary data.**
   - The patient's own identifiers from the Patient resource (names, MRN, phone, address) are replaced with tokens.
   - Pattern identifiers are replaced too.
   - Every date becomes an offset from the request date (`[DATE -19d]`), so the clinical timeline survives.
   - The token map stays in process; the clinician sees quotes re-identified.
2. **Untrusted text.** Instruction-like lines and invisible characters are withheld from the model, and the case is flagged.
3. **Verbatim quotes.** A "yes" counts only if its quote appears verbatim in the note it names. A paraphrase or an invented sentence is discarded.
4. **"No" in the notes is not "no" in the patient.** A negative or unclear answer makes the criterion `insufficient`, not `not_met`.

Providers: `AnthropicReviewer` (a forced tool call with the Pydantic schema) for production, and `CueReviewer` (policy cue phrases with negation handling) for tests and offline runs.

## The gateway (`tools.py`)

| control | effect |
|---|---|
| role allowlist | `planner` → policy; `evidence` → FHIR reads; `note_reviewer` → notes; `submitter` → submit; `mcp_client` → read-only tools |
| patient binding | each case is bound to one patient; another patient's id in an argument, or a resource read that belongs to someone else, is refused |
| readable types | Patient, Practitioner and other resources are not exposed as tools |
| writes | `submit_prior_auth` requires an HMAC approval token over (case, exact bundle hash, reviewer), minted only by the clinician sign-off; a changed bundle invalidates it |
| audit | every call, allowed or denied, goes to a hash-chained log; approval tokens are masked and bundles are logged by hash |

## Human in the loop, and no automated denials

Every case pauses at `clinician_signoff`, with the recommendation, the missing items, the flags and the full criteria tree. The recommendation is one of:
- `meets_criteria`
- `needs_information`
- `clinician_review_required`

The agent never produces a denial, consistent with requirements that adverse medical-necessity determinations be made by a qualified clinician. Only a named reviewer with an NPI can submit, request information or withdraw.

## MCP

```bash
priorauth mcp --case PA-123 --patient pt-redflag --policy MRI-LUMBAR     # stdio MCP server
```

The server exposes `get_policy_criteria`, `search_records`, `list_notes`, `read_note` (redacted and scanned) and `evaluate_structured_criteria`. They run through the case's gateway as the read-only `mcp_client` role. An external agent therefore gets the same controls as the built-in graph, and it has no write tool.

## Run it

```bash
uv venv && uv pip install -e ".[dev,mcp]"
priorauth run --patient pt-redflag --policy MRI-LUMBAR     # synthetic case up to sign-off
priorauth serve                                            # API on :8720
PA_REVIEWER=anthropic priorauth serve                      # Claude note reviewer; needs ANTHROPIC_API_KEY
pytest -q
```

| endpoint | purpose |
|---|---|
| `POST /cases` | open a case; runs to sign-off |
| `GET /cases/{id}` | criteria tree, missing items, flags, PAS bundle, status, trace |
| `POST /cases/{id}/signoff` | clinician: `submit` / `request_information` / `withdraw` |
| `GET /cases/{id}/audit` | tool-call log and hash-chain check |

## Synthetic scenarios (`sample.py`, no real patients)

| patient | policy | outcome |
|---|---|---|
| `pt-meets` | GLP-1 for T2D | meets criteria: A1c 8.1, metformin for 240 days |
| `pt-short` | GLP-1 for T2D | clinician review: metformin for only 40 of 90 days |
| `pt-redflag` | MRI lumbar | meets criteria through the note: "new left foot drop", although PT ran only 3 weeks |
| `pt-inject` | MRI lumbar | needs information; the instruction in the note is withheld and flagged |

## Layout

```
src/priorauth/  fhir, criteria, phi, guard, review, tools (gateway, audit, mock payer), pas, graph, sample, api, cli, mcp_servers/
policies/       payer policies (synthetic)
docs/adr/       design decisions
```
