"""Client for the project-scoped Foundry Hosted Agents Invocations protocol."""
import asyncio
import logging
import re
from contextlib import asynccontextmanager
from urllib.parse import quote, urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field

from .config import credential, required

ROLES = ("A1", "A2", "A3", "A4", "Rework")
HOSTED_VERSION = "1"
SCOPE = "https://ai.azure.com/.default"
PARAMS = {"api-version": "v1"}
RUNTIME = "Microsoft Foundry Hosted Agent (MAF)"
log = logging.getLogger(__name__)


class InvocationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: str
    model: str
    data: dict
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)


def project_endpoint(value):
    endpoint = urlsplit(value.rstrip("/"))
    if (endpoint.scheme != "https" or not endpoint.hostname or
            not endpoint.hostname.endswith(".services.ai.azure.com") or
            endpoint.netloc != endpoint.hostname or endpoint.query or endpoint.fragment or
            not re.fullmatch(r"/api/projects/[A-Za-z0-9_-]+", endpoint.path)):
        raise ValueError("FOUNDRY_PROJECT_ENDPOINT must be the HTTPS endpoint of the Foundry project.")
    return endpoint.geturl()


def agent_name(role, release):
    if role not in ROLES or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", release) or len(release) > 44:
        raise ValueError("Use a registered agent role and a lowercase Foundry release tag of at most 44 characters.")
    return f"as400-{role.lower()}-{release}"


def hosted_settings(release=None):
    endpoint, = required("FOUNDRY_PROJECT_ENDPOINT")
    if release is None:
        release, = required("FOUNDRY_AGENT_RELEASE")
    agent_name("A1", release)
    return project_endpoint(endpoint), release


class HostedAgent:
    def __init__(self, role, release=None):
        endpoint, release = hosted_settings(release)
        self.role = role
        self.name = agent_name(role, release)
        self.identity = None
        self.client = httpx.AsyncClient(base_url=f"{endpoint}/agents/{self.name}/endpoint/",
                                        timeout=httpx.Timeout(185, connect=15))

    async def headers(self):
        if self.identity is None:
            self.identity = credential()
        token = await asyncio.to_thread(self.identity.get_token, SCOPE)
        return {"Authorization": f"Bearer {token.token}"}

    async def __aenter__(self):
        await self.client.__aenter__()
        return self

    async def __aexit__(self, *args):
        try:
            await self.client.__aexit__(*args)
        finally:
            if self.identity is not None:
                self.identity.close()

    @asynccontextmanager
    async def session(self):
        response = await self.client.post("sessions", params=PARAMS, headers=await self.headers(), json={
            "version_indicator": {"type": "version_ref", "agent_version": HOSTED_VERSION},
        })
        response.raise_for_status()
        session_id = response.json()["agent_session_id"]
        if not isinstance(session_id, str) or not session_id:
            raise ValueError("Foundry returned no hosted agent session ID.")
        try:
            yield session_id
        finally:
            try:
                closed = await self.client.delete("sessions/" + quote(session_id, safe=""), params=PARAMS,
                                                  headers=await self.headers(), timeout=10)
                if closed.status_code != 404:
                    closed.raise_for_status()
            except httpx.HTTPError as exc:
                log.warning("Could not delete %s session (%s)", self.name, type(exc).__name__)

    async def invoke(self, session_id, payload):
        response = await self.client.post("protocols/invocations", headers=await self.headers(),
                                          params={**PARAMS, "agent_session_id": session_id}, json=payload)
        response.raise_for_status()
        result = InvocationResult.model_validate(response.json())
        if result.role != self.role:
            raise ValueError("Foundry returned a response from an unexpected agent role.")
        return result

