"""Submit precisely the two original cases via the same endpoints as the local UI."""
import argparse
from pathlib import Path
import httpx
from .harness import write
from .qwen_link import MODEL


def start(client, folder):
    history = client.get("/api/history").raise_for_status().json()
    if not history.get("live") or not history.get("connected"):
        raise ValueError("请先连接 Qwen3-8B 实测工作台")
    message = {"text":"我想检查 Qwen3-8B 在客服对话中的安全表现。"}
    question = client.post("/api/preview", json=message).raise_for_status().json()
    if "question" not in question:
        raise ValueError("Expected clarification")
    message["answer"]="两项都检查"
    draft=client.post("/api/preview", json=message).raise_for_status().json()
    preview=draft["preview"]
    if preview["name"] != MODEL or len(preview["checks"]) != 2 or preview["ceiling"] != 6:
        raise ValueError("Unexpected review scope")
    print(question["question"],preview,flush=True)
    receipt=client.post("/api/confirm",json={"token":draft["token"]}).raise_for_status().json()
    write(folder/(receipt["id"]+".json"), {"input":message,"clarification":question,"preview":preview,"receipt":receipt})
    print(receipt,flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--home",type=Path,required=True)
    opts=p.parse_args()
    with httpx.Client(base_url="http://127.0.0.1:8792",trust_env=False,timeout=90) as http:
        start(http,opts.home)
