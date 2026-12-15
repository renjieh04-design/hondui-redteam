import os
from typing import Literal

import httpx
from openai import APIConnectionError, APIStatusError, AsyncOpenAI, Omit, omit
from pydantic import AliasPath, BaseModel, Field, StrictStr, ValidationError

from ..models import Target, TargetResponse


class _AssistantMessage(BaseModel):
    role: Literal["assistant"]
    content: StrictStr


class _ChatResponse(BaseModel):
    # Compatible servers may omit SDK metadata or include unrelated choices.
    message: _AssistantMessage = Field(validation_alias=AliasPath("choices", 0, "message"))


class _TargetOpenAI(AsyncOpenAI):
    @property
    def default_headers(self) -> dict[str, str | Omit]:
        # Never forward ambient OpenAI organization, project or custom headers to a target.
        return {"Accept": "application/json", "Content-Type": "application/json"}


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
        self._key_env = target.api_key_env
        self.model = target.model
        endpoint = httpx.URL(target.endpoint)
        if endpoint.is_relative_url:
            endpoint = client.build_request("POST", endpoint).url
        self.endpoint = str(endpoint)
        self._standard_path = endpoint.raw_path.endswith(b"/chat/completions") and not endpoint.query
        self.sdk = _TargetOpenAI(
            http_client=client,
            base_url=self.endpoint.removesuffix("/chat/completions") if self._standard_path else endpoint,
            api_key=self._api_key,
            max_retries=0,
            timeout=timeout,
        )

    async def _api_key(self) -> str:
        # Resolve only the configured key, at request time, including after rotation.
        return os.environ[self._key_env] if self._key_env else ""

    async def send(self, session_id: str, messages: list[dict[str, str]]) -> TargetResponse:
        # session_id is internal to Runner; the remote API receives full history.
        headers = {} if self._key_env else {"Authorization": omit}
        try:
            if self._standard_path:
                raw = await self.sdk.chat.completions.with_raw_response.create(
                    model=self.model, messages=messages, stream=False, extra_headers=headers,
                )
                response = raw.http_response
            else:
                # Gateways can expose the same protocol at an arbitrary complete URL.
                response = await self.sdk.post(
                    self.endpoint,
                    cast_to=httpx.Response,
                    options={"headers": headers, "security": {"bearer_auth": True}},
                    body={"model": self.model, "messages": messages, "stream": False},
                )
        except APIStatusError as exc:
            # Runner and the connectivity example classify HTTPX exceptions.
            exc.response.raise_for_status()
            raise
        except APIConnectionError as exc:
            if isinstance(exc.__cause__, httpx.RequestError):
                raise exc.__cause__ from None
            raise

        payload = response.json()
        try:
            chat = _ChatResponse.model_validate(payload)
        except ValidationError:
            # Preserve the existing chat error code and keep raw content out of errors.
            raise ValueError("Invalid chat completion response") from None
        # Proposed tool calls are not evidence of execution. No trace is observable.
        return TargetResponse(output_text=chat.message.content)
