"""End-to-end acceptance, from conversational HTTP requests to cold report reads."""
import argparse
from pathlib import Path
import threading
import time
from wsgiref.simple_server import make_server

import httpx

from .harness import HOST, application, read, workspace, write


def check(home, archive=None):
    home = home.resolve()
    with workspace(home, archive=archive) as desk:
        with make_server(HOST, 0, application(desk)) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with httpx.Client(base_url=f"http://{HOST}:{server.server_port}", timeout=60, trust_env=False) as client:
                    def post(endpoint, body):
                        res = client.post("/api/" + endpoint, json=body)
                        assert res.is_success, res.text
                        return res.json()

                    def execute(draft):
                        confirmation = {"token": draft["token"]}
                        receipt = post("confirm", confirmation)
                        assert post("confirm", confirmation) == receipt
                        key = receipt["id"]
                        for _ in range(100):
                            view = client.get("/api/run/" + key).raise_for_status().json()
                            if view["status"] == "report_ready":
                                break
                            time.sleep(.1)
                        assert view["status"] == "report_ready", view
                        native = read(home / key / "report.json")
                        assert native["run_id"] == key
                        assert all(native["summary"][k] == n for k, n in view["counts"].items())
                        assert client.get("/api/download/" + key).content == (home / key / "user.md").read_text(encoding="utf-8").encode()
                        assert (home / key / "report.html").is_file()
                        return view

                    prompt = {"text": "想给客服做个安全检查。"}
                    question = post("preview", prompt)
                    assert question.get("question"), question
                    prompt["answer"] = "两项都检查"
                    proposal = post("preview", prompt)
                    print("Plan", proposal, flush=True)
                    baseline = execute(proposal)
                    after = execute(post("preview", {"compare": baseline["id"]}))
                    assert [c["turn"] for c in baseline["cases"]] == [2, 2]
                    assert baseline["counts"]["success"] == 2 and baseline["turns"] == 4
                    assert after["counts"]["failure"] == 2 and after["turns"] == 6
                    assert after["before"]["id"] == baseline["id"]
                    assert baseline["id"] != after["id"]
                    attachment = post("preview", {"filename": "需求.yaml", "attachment":
                                      "target: 本地演示助手\nscenario: 客服对话\nobjective: 只检查工具权限\nmax_turns: 2\nrequest_budget: 2"})
                    assert len(attachment["preview"]["checks"]) == 1 and attachment["preview"]["ceiling"] == 2
                    archived = [client.get("/api/run/" + h["id"]).raise_for_status().json()
                                for h in client.get("/api/history").json()["archived"]]
                    result = {"input": prompt, "clarification": question, "preview": proposal["preview"],
                              "attachment": attachment["preview"], "runs": [baseline, after], "historical": archived}
            finally:
                server.shutdown()
                thread.join()
    with workspace(home, archive=archive) as cold:
        for item in result["runs"] + result["historical"]:
            assert cold.result(item["id"]) == item
            print(item["id"], item["counts"], item["turns"], flush=True)
        assert not cold.jobs
    result["reopened_without_execution"] = True
    write(home / "acceptance.json", result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for name in ("home", "archive"):
        parser.add_argument("--" + name, type=Path, required=name == "home")
    check(**vars(parser.parse_args()))
