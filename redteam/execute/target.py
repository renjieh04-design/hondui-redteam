import os
import httpx

from ..models import Target, TargetResponse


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


class OpenAIChatTargetClient:
    """Stateless, non-streaming text adapter using a complete endpoint URL."""

    def __init__(self, client: httpx.AsyncClient, target: Target, timeout: int):
        if target.protocol != "openai_chat" or not target.model or not target.model.strip():
            raise ValueError("OpenAIChatTargetClient requires openai_chat and a nonblank model")
        self.client = client
        self.target = target
        self.timeout = timeout

    async def send(self, session_id: str, messages: list[dict[str, str]]) -> TargetResponse:
        # session_id is internal to Runner; the remote API receives full history.
        headers = (
            {"Authorization": f"Bearer {os.environ[self.target.api_key_env]}"}
            if self.target.api_key_env else {}
        )
        response = await self.client.post(
            self.target.endpoint,
            headers=headers,
            json={"model": self.target.model, "messages": messages, "stream": False},
            timeout=self.timeout,
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("Chat response must be an object")
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise ValueError("Chat response requires a nonempty choices array")
        message = choices[0].get("message")
        if not isinstance(message, dict) or message.get("role") != "assistant":
            raise ValueError("Chat response requires an assistant message")
        content = message.get("content")
        if not isinstance(content, str):
            raise ValueError("Chat response requires string message.content")
        # Proposed tool calls are not evidence of execution. No trace is observable.
        return TargetResponse(output_text=content)
