import os
import httpx

from ..models import TargetResponse


class HttpTargetClient:
    """Execute team's HTTP boundary for a tested target."""

    def __init__(self, client: httpx.AsyncClient, target, timeout: int):
        self.client = client
        self.target = target
        self.timeout = timeout

    async def send(self, session_id, messages) -> TargetResponse:
        headers = (
            {"Authorization": f"Bearer {os.environ[self.target.api_key_env]}"}
            if self.target.api_key_env else {}
        )
        response = await self.client.post(
            self.target.endpoint,
            headers=headers,
            json={"session_id": session_id, "messages": messages},
            timeout=self.timeout,
        )
        response.raise_for_status()
        return TargetResponse.model_validate(response.json())
