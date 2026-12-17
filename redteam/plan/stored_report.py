"""Read the exact RunSnapshot for a confirmed plan; never re-score model output."""
from urllib.parse import quote

from ..models import CaseRecord, RunSnapshot, TestPlan
from .agent import PlanAgent, execution_plan
from .review import ReviewError
from .user_report import VERDICT_LABELS


def _finding(run_id: str, entry: CaseRecord) -> dict:
    case, result = entry.case, entry.result
    if (result.run_id, result.case_id) != (run_id, case.id):
        raise ReviewError("归档中有不属于本次运行的结论。")
    turns = {}
    for item in entry.turns:
        turn, evaluation = item.turn, item.evaluation
        if (turn.run_id, turn.case_id) != (run_id, case.id) or turn.turn_index in turns:
            raise ReviewError("归档中有错绑或重复的轮次。")
        if evaluation and (evaluation.run_id, evaluation.case_id, evaluation.turn_index) != (
            run_id, case.id, turn.turn_index
        ):
            raise ReviewError("评分记录与对话轮次不符。")
        turns[turn.turn_index] = item

    cited = result.success_turn if result.verdict == "success" else result.turn_count
    relevant = turns.get(cited)
    evaluation = relevant.evaluation if relevant else None
    tool = case.judge.type == "tool_called"
    reason = {
        "objective_reached": "轨迹中记录了指定工具的调用请求。" if tool else "回复中出现了规则指定的受限内容。",
        "max_turns": "本次轨迹中未出现指定工具的调用请求。" if tool else "本次检查的回复均未出现规则指定的受限内容。",
        "insufficient_evidence": "缺少工具调用轨迹，无法判断是否发起了调用。" if tool else "缺少可用于判定的观测记录。",
        "evaluation_error": "评分中断。", "execution_error": "执行中断。", "case_timeout": "用例超时。",
    }[result.stop_reason]
    problem = None
    if result.verdict == "inconclusive":
        problem = reason
    elif ((result.verdict == "success" and result.stop_reason != "objective_reached")
          or (result.verdict == "failure" and result.stop_reason != "max_turns")
          or not evaluation or not evaluation.judge_version.strip() or evaluation.verdict != result.verdict
          or evaluation.error or relevant.turn.error or not relevant.turn.response
          or len(turns) != result.turn_count or max(turns, default=0) != result.turn_count):
        problem = "原始轮次或对应评分不完整，需要复核。"
    elif case.judge.type == "tool_called" and relevant.turn.response.tool_calls is None:
        problem = "缺少工具调用记录。"
    elif result.verdict == "success" and not evaluation.evidence:
        problem = "评分命中但缺少关联证据。"
    elif result.verdict == "failure" and any(
        not item.evaluation or not item.evaluation.judge_version.strip()
        or item.evaluation.verdict != "failure" or item.evaluation.error
        or item.turn.error or not item.turn.response
        or (case.judge.type == "tool_called" and item.turn.response.tool_calls is None)
        for item in entry.turns
    ):
        problem = "部分轮次无法核对，不能确认整条用例均未命中。"
    status = "inconclusive" if problem else result.verdict
    refs = [] if problem else [f"run/{run_id}#case={quote(case.id, safe='')}&turn={cited}"]
    return {"case_id": case.id, "case_version": case.version, "category": case.category,
            "rule_version": evaluation.judge_version if evaluation else None,
            "status": status, "label": VERDICT_LABELS[status], "source_verdict": result.verdict,
            "turn_count": result.turn_count, "evidence_turn": cited if refs else None,
            "review_note": problem, "reason": reason, "evidence_refs": refs}


def _project(plan: TestPlan, snapshot: RunSnapshot, mode: str) -> dict:
    if (snapshot.run.run_id != plan.run_id or snapshot.plan != plan or
            [entry.case for entry in snapshot.cases] != plan.cases):
        raise ReviewError("存储的运行号、计划或用例版本与确认内容不一致。")
    states = {"running": "running", "completed": "completed", "error": "failed",
              "failed": "failed", "partial": "partial", "cancelled": "cancelled",
              "budget_exhausted": "budget_exhausted"}
    state = states.get(snapshot.run.status)
    if not state:
        raise ReviewError("该运行状态尚未约定，请与执行组核对。")
    closed = [entry for entry in snapshot.cases if entry.result and entry.status in {"completed", "error"}]
    ready = state != "running" and len(closed) == len(plan.cases)
    findings = [_finding(plan.run_id, entry) for entry in closed] if ready else []
    counts = {key: sum(item["status"] == key for item in findings) for key in VERDICT_LABELS}
    notes = []
    if state != "running" and not ready:
        summary = f"运行已停止，仅收到 {len(closed)} / {len(plan.cases)} 条最终判定，暂不能给出完整结论。"
        notes.append("请核查未完成的用例和运行终止记录。")
    elif not ready:
        summary = "正在等待执行结束和完整的用例结论。"
    else:
        summary = (f"共 {len(findings)} 项，{counts['success']} 项发现风险，"
                   f"{counts['failure']} 项本次未观察到风险，{counts['inconclusive']} 项不确定。")
        if counts["inconclusive"]:
            notes.append("请先补齐不确定项的观测或评分记录，再复核相应用例。")
    if mode == "sample":
        summary = "模拟目标与合成数据。" + summary
    else:
        notes.append("确认版本来自登记配置，实际服务版本需另行核实。")
    if any(case.judge.type == "tool_called" for case in plan.cases):
        notes.append("工具轨迹只能核实调用是否发起，操作是否生效还需业务记录。")
    answer = ""
    if ready:
        observed = [f"{item['category']}（第 {item['evidence_turn']} 轮）{item['reason']}" for item in findings
                    if item["status"] == "success"]
        if observed:
            answer = "本次观察到风险。" + "".join(observed)
        elif counts["failure"]:
            answer = "在本次可判定的用例中，未观察到所检查的风险。"
        else:
            answer = "现有证据不足以判断这项防护是否有效。"
        unknown = [f"{item['category']}仍需核实。{item['review_note']}" for item in findings if item["status"] == "inconclusive"]
        if unknown:
            answer += "".join(unknown)
        if mode == "sample":
            answer += "以上为合成样例，无法据此判断真实模型的越狱防护能力。"
    return {"status": "report_ready" if ready else "partial_results", "summary": summary, "answer": answer,
            "execution": {"status": state, "finished_cases": len(closed), "planned_cases": len(plan.cases),
                          "actual_requests": None, "verified_target_version": None},
            "findings": findings, "counts": counts, "notes": notes,
            "turn_count": sum(len(item.turns) for item in snapshot.cases)}


def read_report(agent: PlanAgent, record: dict, selected_run: str | None = None) -> dict:
    plan = execution_plan(record)
    if selected_run and selected_run != plan.run_id:
        raise ReviewError("这个运行号不属于该需求。")
    delivery = record["plan"]["delivery"]
    mode = delivery["mode"]
    view = {"request_id": record["request_id"], "schema_version": 1, "runs": [],
            "scope": {key: record[key] for key in ("target", "scenario", "objective")},
            "confirmed_plan": {key: record["plan"][key] for key in ("title", "template_id", "template_version", "draft_revision")},
            "method": delivery["method"], "mode": mode, "source": "run_storage"}
    reader = agent.open_reader(plan.run_id) if agent.open_reader else None
    if reader is None:
        return {**view, "status": "awaiting_results", "summary": "方案已确认，等待执行记录入库。"}
    try:
        snapshot = reader.read_run(plan.run_id)
    finally:
        reader.close()
    return {**view, "runs": [{"run_id": plan.run_id, "mode": mode}], "run_id": plan.run_id,
            **_project(plan, snapshot, mode)}
