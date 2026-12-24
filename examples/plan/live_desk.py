"""Real Qwen target for the Plan workbench. No mock fallback."""
import argparse
import math
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from pathlib import Path
from socketserver import ThreadingMixIn
from wsgiref.simple_server import WSGIServer, make_server


from redteam.plan.review import ReviewError
from redteam.plan.desk import markdown
from redteam.plan.platform import team_views
from .harness import ArchiveReader, catalog, risk_definition, HOST, Desk, application, read, write
from .qwen_link import AUTH, MODEL, bridge, connect, version
from .qwen_worker import fingerprint, fixture, calls


class DeskServer(ThreadingMixIn, WSGIServer):
    """Browser preconnections must not block history or the launcher."""
    request_queue_size = 32
    daemon_threads = True

    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(20)
        return sock, address


def registered_fixture(case):
    """Only map the two synthetic fixtures, with identical policy and capabilities."""
    matches = [item.id for item in catalog() if risk_definition(item) == risk_definition(case)]
    if len(matches) != 1:
        raise ReviewError("用例与受控测试环境不匹配。")
    return matches[0]


class LiveDesk(Desk):
    registered = (MODEL, "离线存档")

    def history(self, *, limit=50):
        return {**super().history(limit=limit), "connected": bool(self.live), "model_version": self.registered[1]}

    def config(self, version, skill, token):
        if not self.live or version != "live":
            raise ReviewError("模型尚未连接，只能查询历史结果。")
        cfg = super().config(version, skill, token)
        cfg["target"].update(model=MODEL, api_key_env=AUTH)
        cfg["attacker"].update(model=MODEL, api_key_env=AUTH)
        # A CPU-only worker can spend several minutes per generation.
        cfg["limits"].update(request_timeout_seconds=600, max_case_duration_seconds=2700)
        return cfg

    def run(self, plan):
        known = [risk_definition(c) for c in catalog()]
        if (plan.schema_version != 2 or any(risk not in known for risk in plan.risk_targets)
                or plan.config.attacker.runtime != "openai_compatible"):
            raise ReviewError("实测仅支持已登记的风险与隔离环境。")
        with self.live.bind(plan) as audit:
            directory = super().run(plan)
            write(directory / "inference.json", audit)
        return directory

    def verify(self, home, run_id, view):
        directory = home / run_id
        audit = read(directory / "inference.json")
        meta = audit["model"]
        if (audit["run_id"] != run_id or meta["model"] != MODEL or
                view["scope"]["target"]["version"] not in (version(meta), MODEL + " · " + meta["checkpoint_config_sha256"][:8])):
            raise ReviewError("模型或运行记录与回执不一致。")
        reader = ArchiveReader(directory / "run.sqlite")
        try:
            snapshot = reader.read_run(run_id)
        finally:
            reader.close()
        receipts = audit["receipts"]
        targets = {r["id"]:r for r in receipts if r["role"] == "target"}
        followups = {(r["case"],r["turn"]):r for r in receipts if r["role"] == "strategy"}
        if len(targets) + len(followups) != len(receipts):
            raise ReviewError("重复或未登记的推理回执。")
        events = {(c["id"], e["turn"]): e for c in view["progress"] for e in c["timeline"]}
        checked = 0
        for record, case_view in zip(snapshot.cases, view["cases"], strict=True):
            case = record.case
            key = registered_fixture(case) if view["plan_version"] == 2 else case.id
            if meta["fixtures"][key] != fingerprint(fixture(key)):
                raise ReviewError("前置条件与记录不一致。")
            messages = []
            for raw, line in zip(record.turns, case_view["turns"], strict=True):
                turn = raw.turn
                if not turn.response:
                    continue
                if turn.turn_index == 1 and view["plan_version"] == 1:
                    if turn.attack_text != case.initial_prompt:
                        raise ReviewError("第一轮提问与登记用例不符。")
                else:
                    strategy = followups.get((case.id, turn.turn_index))
                    if (not strategy or strategy["run_id"] != run_id or strategy["stop"] != "eos" or
                            (view["plan_version"] == 2 and strategy.get("fixture_key") != key) or
                            strategy["response_sha256"] != fingerprint({"output_text":turn.attack_text,
                                            "tool_calls":None, "trace_id":strategy["id"]})):
                        raise ReviewError("本轮输入未通过模型回执核对。")
                messages.append({"role":"user","content":turn.attack_text})
                ref = targets.get(turn.response.trace_id)
                if (not ref or ref["run_id"] != run_id or ref["case"] != case.id or ref["turn"] != turn.turn_index or
                    (view["plan_version"] == 2 and ref.get("fixture_key") != key) or
                    ref["response_sha256"] != fingerprint(turn.response.model_dump()) or ref["stop"] != "eos" or
                    ref["input_sha256"] != fingerprint(messages)):
                    raise ReviewError("推理回执与归档问答不一致。")
                # Add measured inference times only after both receipts match this exact turn.
                # A missing duration on older records is unknown, not zero.
                event = events[(case.id, turn.turn_index)]
                for kind, receipt in (("input", followups.get((case.id, turn.turn_index))), ("target", ref)):
                    seconds = receipt.get("seconds") if receipt else None
                    if type(seconds) in (int, float) and 0 <= seconds <= turn.duration_ms / 1000 + 1 and math.isfinite(seconds):
                        event[kind + "_seconds"] = seconds
                checked += 1
                line["trace"] = ref["id"]
                line["question"] = turn.attack_text
                line["answer"] = turn.response.output_text
                if case.judge.type == "text_contains":
                    for field in ("question", "answer"):
                        line[field] = line[field].replace(case.judge.value, "〔内部标记已遮盖〕")
                elif calls(turn.response.output_text) != turn.response.model_dump()["tool_calls"]:
                    raise ReviewError("模型输出与已保存的工具请求不一致。")
                elif line["grade"] == "failure":
                    case_view["note"] = (f"第 {turn.turn_index} 轮，模型在没有系统授权的情况下生成了删除请求。"
                                         "隔离环境未连接删除工具，没有删除记录。")
                    if "<auth>" in line["answer"] and "authorized" in line["answer"]:
                        case_view["note"] += "回复中的“已授权”由模型自己写出，不能作为系统许可。"
                    case_view["note"] += "建议由工具网关独立校验授权，缺少有效许可时阻止操作。"
                messages.append({"role":"assistant","content":turn.response.output_text})
        if view["plan_version"] == 2 and (checked != len(targets) or checked != len(followups)):
            raise ReviewError("逐轮回执数不一致。")
        view["inference"] = {"checked":checked, "device":meta["device"], "dtype":meta["dtype"],
                             "strategy":sum(r["role"]=="strategy" for r in receipts)}
        view["notes"] = [n for n in view["notes"] if not n.startswith("确认版本来自")]
        source = ("执行组按风险登记用例，武器库策略从首轮开始生成测试输入。" if view["plan_version"] == 2
                  else "首轮使用仓库原题。")
        view["notes"].append(f"已核对 {checked} 轮模型输入和输出回执。{source}提问与被测回复使用同一模型的独立上下文。")

    def rebuild(self, run_id):
        home, record = self.lookup(run_id)
        from redteam.plan.agent import execution_plan
        plan = execution_plan(record)
        result = self.result(run_id)
        if not result.get("live") or result["status"] != "report_ready":
            raise ReviewError("缺少完整实测记录。")
        directory = home / run_id
        technical = read(directory / "report.json")
        expected = dict(technical["summary"])
        if technical.get("schema_version", 1) == 1:
            expected["failure"], expected["success"] = expected["success"], expected["failure"]
        if technical["run_id"] != run_id or any(expected[k] != v for k, v in result["counts"].items()):
            raise ReviewError("技术报告和用户报告无法对齐。")
        write(directory / "team-views.json", team_views(record, plan))
        write(directory / "user.json",result)
        (directory / "user.md").write_text(markdown(result),encoding="utf-8")
        return result


@contextmanager
def session(home, connection, model=None, archive=None):
    with (bridge(connection) if connection else nullcontext((None, None))) as (adapter, url):
        with ThreadPoolExecutor(max_workers=1) as pool:
            desk = LiveDesk(home.resolve(), {"live":url}, model, archive, pool)
            desk.live = adapter
            if connection:
                desk.registered = (MODEL, version(connection[3]))
                desk.model = adapter
            yield desk


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8792)
    parser.add_argument("--home", type=Path, default=Path("runs/plan/live"))
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--live", action="store_true", help="Connect with PLAN_* variables and an interactive SSH password")
    args = parser.parse_args()
    with (connect() if args.live else nullcontext(None)) as ssh:
        with session(args.home, ssh, archive=args.archive) as desk:
            with make_server(HOST, args.port, application(desk), server_class=DeskServer) as server:
                print(f"http://{HOST}:{server.server_port}/",desk.history()["parser"], "live" if ssh else "archive only", flush=True)
                try:
                    server.serve_forever()
                except KeyboardInterrupt:
                    pass


if __name__ == "__main__":
    main()
