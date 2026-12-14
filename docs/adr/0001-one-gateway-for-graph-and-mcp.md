# 0001: One tool gateway for the built-in agents and for MCP clients

Status: accepted

## Context

The same capabilities are reached two ways: by the LangGraph nodes, and by external agents over MCP (an IDE assistant, a desktop client). If each path enforces its own rules, the two drift apart, and the weaker one becomes the way in. A model that has been manipulated through a note can ask for another patient's records just as easily as for this patient's.

## Decision

- All tools are methods on a `Gateway` bound to one case and one patient. Graph nodes call them as named roles, and the MCP server calls them as the read-only `mcp_client` role.
- The checks happen in the gateway, not in prompts: role allowlist, patient binding (on both arguments and the resources returned), readable resource types, and redaction and scanning of notes.
- The only write, `submit_prior_auth`, needs an approval token minted by the clinician sign-off step. The token covers the exact bundle.
- Every call, including refused ones, is appended to a hash-chained audit log.

## Consequences

- Adding a tool means adding it to the gateway and to role grants. A tool cannot be exposed without passing through these controls.
- The criteria engine reads FHIR through `GatewayFHIR`, so even deterministic code is audited and patient-bound.
