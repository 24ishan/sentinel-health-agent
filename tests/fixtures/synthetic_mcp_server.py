"""Standalone fictional records. No application imports or configuration."""

from typing import Annotated

from mcp.server import MCPServer
from pydantic import Field


def check(organization: str, principal: str, patient: str):
    if (organization, principal, patient) != ("demo-org", "demo-nurse", "demo-patient"):
        raise ValueError("Unknown synthetic scope")


def build():
    server = MCPServer("sentinel-synthetic")

    @server.tool(structured_output=False)
    async def get_patient_profile(
        organization: str, principal: str, patient: str
    ) -> str:
        check(organization, principal, patient)
        return "Fictional profile: River Example"

    @server.tool(structured_output=False)
    async def get_medical_history(
        organization: str, principal: str, patient: str
    ) -> str:
        check(organization, principal, patient)
        return "Fictional history: seasonal allergies"

    @server.tool(structured_output=False)
    async def get_recent_alerts(
        organization: str,
        principal: str,
        patient: str,
        limit: Annotated[int, Field(strict=True, ge=1, le=20)],
    ) -> str:
        check(organization, principal, patient)
        return "Fictional alerts: " + ", ".join(["sample A", "sample B"][:limit])

    return server


if __name__ == "__main__":
    build().run(transport="stdio")
