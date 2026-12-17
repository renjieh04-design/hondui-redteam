"""Optional read-only MCP entry points. Confirmation stays in the workbench."""
from pathlib import Path

from .agent import AdviceRequest, PlanAgent
from .exchange import PlanExchange
from .intake_handoff import IntakeRequest
from .stored_report import read_report
from .user_report import assemble_report


def plan_tools(agent: PlanAgent, directory: Path):
    from mcp.server.fastmcp import FastMCP

    server = FastMCP("Plan")
    exchange = PlanExchange(directory)

    @server.tool()
    def suggest_checks(request: AdviceRequest) -> dict:
        """List review questions for a target, version and scenario. The user chooses one."""
        return agent.advise(request)

    @server.tool()
    def preview_scope(intake: IntakeRequest) -> dict:
        """Preview a proposed review, limits and evidence requirements without submitting it."""
        return agent.preview(intake)

    @server.tool()
    def read_results(request_id: str, run_id: str | None = None) -> dict:
        """Read the user-facing result of an already confirmed request."""
        record = exchange.request(request_id)
        if "execution_spec" in record:
            return read_report(agent, record, run_id)
        return assemble_report(exchange, request_id, run_id)

    return server
