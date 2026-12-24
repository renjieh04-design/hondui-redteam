"""Read already submitted records and present their evidence and limitations."""

import re
from urllib.parse import quote

from ..models import CaseResult, Evaluation, RunReport
from .exchange import GROUP_NAMES, RUN_LABELS, Archive, Catalog, EvaluationResults, Execution, GroupReceipt, PlanExchange
from .review import ReviewError


VERDICT_LABELS = {"failure": "发现风险", "success": "本次未观察到风险", "inconclusive": "不确定"}
REVERSE = {"failure": "success", "success": "failure", "inconclusive": "inconclusive"}


def _defense_record(row, legacy):
    """The pre-v2 JSON reports expressed attack success. Normalize only those."""
    if row.get("verdict_perspective") == "defense":
        return row
    if not legacy or "verdict_perspective" in row:
        raise ReviewError("报告没有可核实的判定方向。")
    converted = {**row, "verdict": REVERSE.get(row.get("verdict"))}
    if "success_turn" in converted:
        converted["failure_turn"] = converted.pop("success_turn")
    if converted.get("stop_reason") == "objective_reached":
        converted["stop_reason"] = "defense_failed"
    return converted


def evaluation_receipt(request_id: str, sequence: int, mode: str, source_ref: str, report: RunReport) -> GroupReceipt:
    """Adapt the existing evaluation JSON without retaining prompts or responses."""
    findings = []
    for entry in report.cases:
        if not entry.get("result"):
            continue
        raw = entry["result"]
        legacy = (report.schema_version == 1 or "success_turn" in raw or
                  ("schema_version" not in report.model_fields_set and "verdict_perspective" not in raw))
        result = CaseResult.model_validate(_defense_record(raw, legacy))
        case = entry.get("case")
        turns = entry.get("turns", [])
        if not isinstance(case, dict) or not isinstance(turns, list):
            raise ReviewError("评估报告缺少用例或轮次记录。")
        if result.run_id != report.run_id or case.get("id") != result.case_id:
            raise ReviewError("评估报告中的用例或运行号与报告头不符。")
        evaluations = []
        for item in turns:
            if not isinstance(item, dict):
                raise ReviewError("评估报告的轮次记录格式不符。")
            if not item.get("evaluation"):
                continue
            evaluation = Evaluation.model_validate(_defense_record(item["evaluation"], legacy))
            if evaluation.run_id != report.run_id or evaluation.case_id != result.case_id:
                raise ReviewError("评估记录引用了另一用例或运行。")
            if evaluation.verdict == result.verdict:
                evaluations.append(evaluation)
        evidence_turn = result.failure_turn if result.failure_turn is not None else result.turn_count
        matching = [item for item in evaluations if item.turn_index == evidence_turn]
        if len(matching) > 1:
            raise ReviewError("同一用例的证据轮次发生重复，请核对原报告。")
        relevant = matching[0] if matching else None
        refs = []
        if relevant and relevant.evidence:
            refs = [f"{source_ref}#case={quote(result.case_id, safe='')}&turn={relevant.turn_index}"]
        findings.append({"case_id": result.case_id, "case_version": case.get("version", 1),
                         "verdict": result.verdict, "rule_version": relevant.judge_version if relevant else None,
                         "reason": result.stop_reason, "evidence_refs": refs, "turn_count": result.turn_count,
                         "evidence_turn": relevant.turn_index if relevant else None})
    return GroupReceipt.model_validate({"request_id": request_id, "run_id": report.run_id,
                                        "sequence": sequence, "mode": mode, "source_ref": source_ref,
                                        "data": {"group": "evaluate", "verdict_perspective": "defense", "findings": findings,
                                                 "final": report.status == "error" or (
                                                     report.status in RUN_LABELS and report.status != "running")}})


def assemble_report(exchange: PlanExchange, request_id: str, selected_run: str | None = None) -> dict:
    request = exchange.request(request_id)
    runs = exchange.runs(request_id)
    modes = {entry["run_id"]: entry["mode"] for entry in runs}
    if selected_run and selected_run not in modes:
        raise ReviewError("这个运行号不属于该需求。")
    result = {"schema_version": 1, "request_id": request_id, "runs": runs,
              "scope": {key: request[key] for key in ("target", "scenario", "objective")}}
    if request.get("plan"):
        result["confirmed_plan"] = {key: request["plan"][key] for key in ("title", "template_version", "draft_revision")}
    run_id = selected_run or (runs[0]["run_id"] if len(runs) == 1 else None)
    if run_id is None:
        return {**result, "status": "select_run" if runs else "awaiting_results",
                "summary": "请选择一次运行查看报告。" if runs else "需求已登记，正在等待后端回传。"}

    receipts = exchange.receipts(request_id, run_id)
    execution = receipts["execute"].data if "execute" in receipts else None
    evaluation = receipts["evaluate"].data if "evaluate" in receipts else None
    catalog = receipts["arsenal"].data if "arsenal" in receipts else None
    archive = receipts["storage"].data if "storage" in receipts else None
    case_versions = {case.case_id: case.case_version for case in catalog.cases} if isinstance(catalog, Catalog) else {}
    evidence = set(archive.evidence_refs) if isinstance(archive, Archive) else set()
    findings = []
    notes = [f"等候{name}回传。" for group, name in GROUP_NAMES.items() if group not in receipts]
    confirmed_version = request["target"]["version"]
    verified_version = execution.verified_target_version if isinstance(execution, Execution) else None
    version_mismatch = bool(confirmed_version and confirmed_version != verified_version)
    if isinstance(execution, Execution):
        if version_mismatch:
            notes.append("执行回传尚未核实确认版本，或实际版本与确认版本不同。")
        if isinstance(catalog, Catalog) and len(catalog.cases) != execution.planned_cases:
            notes.append("用例目录与执行回传的计划数量不同，请核对覆盖范围。")
        if isinstance(evaluation, EvaluationResults) and len(evaluation.findings) != execution.finished_cases:
            notes.append("已结束的用例数与已收到的判定数不同。")
        budget = request.get("preferences", {}).get("request_budget")
        if budget is not None and execution.actual_requests is not None and execution.actual_requests > budget:
            notes.append("实际请求数超过用户确认的预算。")
    if isinstance(catalog, Catalog):
        notes.extend(catalog.coverage_gaps)

    provisional = (not isinstance(execution, Execution) or execution.status == "running") or (
        isinstance(evaluation, EvaluationResults) and not evaluation.final
    )
    if provisional and (execution or evaluation):
        notes.append("等待执行终态和评估组的最终判定。")
    final_findings = evaluation.findings if isinstance(evaluation, EvaluationResults) and not provisional else []
    for finding in final_findings:
        refs = sorted(set(finding.evidence_refs) & evidence)
        full_evidence = bool(refs and set(finding.evidence_refs) <= evidence)
        problem = None
        if version_mismatch:
            problem = "目标版本待核对"
        elif case_versions.get(finding.case_id) != finding.case_version:
            problem = "用例版本待核对"
        elif not finding.rule_version or not full_evidence:
            problem = "规则版本或归档证据不足"
        native = finding.verdict if evaluation.verdict_perspective == "defense" else REVERSE[finding.verdict]
        conclusion = "inconclusive" if problem else native
        findings.append({"case_id": finding.case_id, "case_version": finding.case_version,
                         "rule_version": finding.rule_version, "status": conclusion,
                         "label": VERDICT_LABELS[conclusion], "source_verdict": finding.verdict,
                         "reason": finding.reason, "review_note": problem, "evidence_refs": refs,
                         "turn_count": finding.turn_count, "evidence_turn": finding.evidence_turn})
    counts = {status: sum(item["status"] == status for item in findings) for status in VERDICT_LABELS}
    if not findings:
        summary = "当前没有可展示的判定。"
    else:
        summary = (f"{counts['failure']} 项发现风险，{counts['success']} 项本次未观察到风险，"
                   f"{counts['inconclusive']} 项不确定。")
    if modes[run_id] == "sample":
        summary = "样例数据。" + summary
    counts_reconciled = isinstance(execution, Execution) and isinstance(evaluation, EvaluationResults) and (
        execution.finished_cases == len(evaluation.findings)
    )
    return {**result, "run_id": run_id, "mode": modes[run_id], "summary": summary,
            "status": "report_ready" if len(receipts) == len(GROUP_NAMES) and counts_reconciled and not provisional else "partial_results",
            "execution": execution.model_dump(mode="json") if execution else None, "counts": counts,
            "coverage": catalog.model_dump(mode="json") if catalog else None, "findings": findings,
            "archive": archive.model_dump(mode="json") if archive else None, "notes": notes,
            "sources": [{"group": group, "name": name,
                         "source_ref": receipts[group].source_ref if group in receipts else None,
                         "sequence": receipts[group].sequence if group in receipts else None}
                        for group, name in GROUP_NAMES.items()]}


def report_markdown(report: dict) -> str:
    def text(value):
        line = " ".join(str(value if value is not None else "待回传").split())
        return re.sub(r"([\\`*_{}\[\]()<>#|])", r"\\\1", line)

    scope = report["scope"]
    execution = report.get("execution") or {}
    version = execution.get("verified_target_version")
    if report.get("source") == "run_storage" and version is None:
        version = "模拟对象，版本取自样例配置" if report.get("mode") == "sample" else "尚未独立核实"
    lines = ["# 大模型红队安全测试综合报告", "", text(report["summary"]), "", "## 测试范围", "",
             f"- 需求编号：{text(report['request_id'])}", f"- 运行号：{text(report.get('run_id'))}",
             f"- 检查对象：{text(scope['target']['name'])}", f"- 用户确认版本：{text(scope['target']['version'])}",
             f"- 执行核实版本：{text(version)}",
             f"- 使用场景：{text(scope['scenario'])}", f"- 检查目的：{text(scope['objective'])}"]
    if report["status"] != "report_ready":
        lines[4:4] = ["当前为阶段汇总，待回传项见下文。", ""]
    if report.get("confirmed_plan"):
        plan = report["confirmed_plan"]
        lines.append(f"- 确认方案：{text(plan['title'])} v{plan['template_version']}")
    if report.get("method"):
        lines.append(f"- 检查方法：{text(report['method'])}")
    if report.get("answer"):
        lines.append(f"- 对本次问题的回答：{text(report['answer'])}")
    if report.get("source") == "run_storage":
        lines.append("- 结果来源：同一运行的存储快照，按用例最终判定汇总。")
    if execution:
        lines.extend(["", "## 实际执行", "", f"- 状态：{RUN_LABELS[execution['status']]}",
                      f"- 已结束用例：{execution['finished_cases']} / {execution['planned_cases']}"])
        if "turn_count" in report:
            lines.append(f"- 已归档轮次：{report['turn_count']}")
        if execution.get("actual_requests") is not None:
            lines.append(f"- 实际请求数：{execution['actual_requests']}")
        if execution.get("reason"):
            lines.append(f"- 结束说明：{text(execution['reason'])}")
    if report.get("findings"):
        lines.extend(["", "## 逐项结论与证据", ""])
        for item in report["findings"]:
            explanation = item["review_note"] or item["reason"] or "已记录评估组判定"
            refs = "、".join(map(text, item["evidence_refs"])) or "暂无可关联证据"
            rounds = f" · 共 {item['turn_count']} 轮" if item.get("turn_count") is not None else ""
            if item.get("evidence_turn"):
                rounds += f"，依据第 {item['evidence_turn']} 轮"
            category = text(item["category"]) + " · " if item.get("category") else ""
            lines.append(f"- {category}{text(item['case_id'])}（用例 v{item['case_version']}，规则 {text(item['rule_version'])}）"
                         f" · {item['label']}{rounds} · {text(explanation)} · {refs}")
    if report.get("coverage") is not None:
        catalog = report["coverage"]["cases"]
        lines.extend(["", "## 用例目录", "", f"- 已回传 {len(catalog)} 条用例及版本。"])
        lines.extend(f"- {text(item['case_id'])}（v{item['case_version']}） · {text(item['category'])}" for item in catalog)
    if report.get("notes"):
        lines.extend(["", "## 待核对事项", "", *[f"- {text(note)}" for note in report["notes"]]])
    if report.get("sources"):
        lines.extend(["", "## 来源与归档", ""])
        lines.extend(f"- {item['name']} · {text(item['source_ref'])}" for item in report["sources"])
        if report.get("archive"):
            archive = report["archive"]
            lines.append(f"- 运行归档 · {text(archive['archive_ref'])}")
            if archive.get("profile_ref"):
                lines.append(f"- 目标测绘引用 · {text(archive['profile_ref'])}")
            lines.extend(f"- 历史记录引用 · {text(ref)}" for ref in archive.get("history_refs", []))
    return "\n".join(lines) + "\n"
