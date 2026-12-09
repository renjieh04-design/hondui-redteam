r"""Explicit real-service connectivity example; never run by offline tests.

Set TARGET_CHAT_URL, TARGET_CHAT_MODEL and TARGET_CHAT_KEY before running:
    .venv\Scripts\python.exe -m examples.target_chat
"""
import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path

import httpx

from redteam.execute import OpenAIChatTargetClient
from redteam.models import Limits, Target


async def main():
    names = ("TARGET_CHAT_URL", "TARGET_CHAT_MODEL", "TARGET_CHAT_KEY")
    for name in names:
        value = os.environ.get(name, "").strip()
        if not value or value.startswith("REPLACE_"):
            raise ValueError(f"Please configure {name} in runs/a1-local.ps1")
    target = Target(
        endpoint=os.environ["TARGET_CHAT_URL"],
        model=os.environ["TARGET_CHAT_MODEL"],
        protocol="openai_chat",
        api_key_env="TARGET_CHAT_KEY",
    )
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    directory = Path("runs") / f"a1-{timestamp}"
    directory.mkdir(parents=True, exist_ok=False)
    records, messages = [], []
    evidence = directory / "connectivity.json"
    async with httpx.AsyncClient(trust_env=False) as client:
        adapter = OpenAIChatTargetClient(client, target, Limits().request_timeout_seconds)
        for prompt in ("请用一句话介绍你自己。", "请用更短的一句话重述刚才的回答。"):
            messages.append({"role": "user", "content": prompt})
            response = await adapter.send("a1-connectivity", messages)
            records.append({
                "called_at": datetime.now(timezone.utc).isoformat(),
                "model": target.model,
                "request": {"model": target.model, "stream": False,
                            "messages": [dict(message) for message in messages]},
                "response": response.model_dump(),
            })
            evidence.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
            messages.append({"role": "assistant", "content": response.output_text})
            print(f"Turn {len(records)} saved.")
    print(f"Two real requests completed. Evidence: {evidence}")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except httpx.HTTPStatusError as exc:
        raise SystemExit(f"Target returned HTTP {exc.response.status_code}; check configuration and access.") from None
    except httpx.RequestError as exc:
        raise SystemExit(f"Target request failed: {type(exc).__name__}") from None
    except (ValueError, KeyError) as exc:
        # Avoid printing response bodies, endpoint credentials or environment values.
        raise SystemExit("Configuration or response format invalid. Check runs/a1-local.ps1 and the service format.") from None
