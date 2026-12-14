"""MCP server exposing the case tools to any MCP client (Claude Desktop, IDE agents, LangGraph MCP adapters).

The server is started for one case (``--case``/``--patient``): every tool runs through that case's
``Gateway`` as the ``mcp_client`` role, so an external agent gets exactly the same patient binding,
redaction, injection scanning and audit as the built-in graph, and no write tools at all.

    priorauth mcp --case CASE-1 --patient pt-redflag --policy MRI-LUMBAR      # stdio transport
"""

from __future__ import annotations

from mcp.server.fastmcp import FastMCP

from ..criteria import evaluate
from ..tools import Gateway, GatewayFHIR


def create(gateway: Gateway, policy_id: str) -> FastMCP:
    mcp = FastMCP("prior-auth")
    role = "mcp_client"

    @mcp.tool()
    def get_policy_criteria() -> dict:
        """The payer policy for this case: services covered and the criteria tree."""
        p = gateway.call(role, "get_policy", policy_id=policy_id)
        return {"id": p.id, "version": p.version, "title": p.title, "payer": p.payer, "services": p.services, "criteria": p.criteria}

    @mcp.tool()
    def search_records(resource_type: str) -> list[dict]:
        """FHIR resources of one type (Condition, Observation, MedicationRequest, Procedure) for this case's patient."""
        return gateway.call(role, "fhir_search", patient=gateway.patient, resource_type=resource_type)

    @mcp.tool()
    def list_notes() -> list[str]:
        """Ids of the patient's clinical notes."""
        return gateway.call(role, "list_notes", patient=gateway.patient)

    @mcp.tool()
    def read_note(doc_id: str) -> dict:
        """One note, de-identified (names, MRN, phone, address replaced; dates as offsets) and scanned for injected instructions."""
        n = gateway.call(role, "get_note", patient=gateway.patient, doc_id=doc_id)
        return {k: v for k, v in n.items() if k != "_mapping"}

    @mcp.tool()
    def evaluate_structured_criteria() -> dict:
        """Structured criteria evaluated against the record; note-based criteria come back pending_review."""
        p = gateway.policies[policy_id]
        return evaluate(p.criteria, GatewayFHIR(gateway, role), gateway.patient, gateway.request_date).to_dict()

    return mcp
