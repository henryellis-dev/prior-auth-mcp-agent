"""priorauth CLI: run | mcp | serve."""

from __future__ import annotations

import argparse
import json
from datetime import date


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="priorauth")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run a sample case to sign-off and print the packet")
    r.add_argument("--patient", default="pt-redflag")
    r.add_argument("--policy", default="MRI-LUMBAR")
    m = sub.add_parser("mcp", help="serve one case's tools over MCP (stdio)")
    m.add_argument("--case", required=True)
    m.add_argument("--patient", required=True)
    m.add_argument("--policy", required=True)
    sv = sub.add_parser("serve")
    sv.add_argument("--port", type=int, default=8720)
    a = p.parse_args(argv)

    if a.cmd == "serve":
        import uvicorn

        uvicorn.run("priorauth.api:app", host="0.0.0.0", port=a.port)
        return
    from .api import FHIR_STORE, POLICIES
    from .sample import TODAY
    from .tools import Gateway

    if a.cmd == "mcp":
        from .mcp_servers.server import create

        create(Gateway(a.case, a.patient, FHIR_STORE, POLICIES, date.today()), a.policy).run()
        return
    from .graph import build
    from .review import CueReviewer
    from .tools import MockPayer

    gws = {"CLI": Gateway("CLI", a.patient, FHIR_STORE, POLICIES, TODAY, MockPayer())}
    out = build(gws, CueReviewer()).invoke({"case_id": "CLI", "patient": a.patient, "policy_id": a.policy, "provider_npi": "1234567893",
                                             "coverage_id": "cov-1", "request_date": TODAY.isoformat()}, {"configurable": {"thread_id": "CLI"}})
    print(json.dumps({k: out.get(k) for k in ("recommendation", "missing", "flags", "result")}, indent=2))


if __name__ == "__main__":
    main()
