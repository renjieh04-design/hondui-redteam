"""Plan's read-only view of the teams' records. No runner state transitions here."""
from .review import ReviewError


def case_progress(snapshot):
    """Report only persisted facts, including the gap between a turn and its evaluation."""
    items = []
    run_id = snapshot.run.run_id
    for entry in snapshot.cases:
        key = (run_id, entry.case.id)
        result = entry.result
        if result and (result.run_id, result.case_id) != key:
            raise ReviewError("用例结束记录与运行编号不符。")
        seen = set()
        timeline = []
        evaluated = 0
        for row in entry.turns:
            turn = row.turn
            if (turn.run_id, turn.case_id) != key or turn.turn_index in seen:
                raise ReviewError("进度中存在错绑或重复轮次。")
            seen.add(turn.turn_index)
            score = row.evaluation
            if score:
                if (score.run_id, score.case_id, score.turn_index) != (*key, turn.turn_index):
                    raise ReviewError("逐轮评估与执行记录不匹配。")
                evaluated += 1
            # Only persisted, public facts. Do not expose raw text or model reasoning here.
            timeline.append({
                "turn": turn.turn_index, "started_at": turn.started_at, "duration_ms": turn.duration_ms,
                "response": turn.response is not None, "error": turn.error.stage if turn.error else None,
                "evaluated": bool(score), "evaluation_error": bool(score and score.error),
                "evaluator": score.evaluator_type if score else None,
                "judge_version": score.judge_version if score else None,
                "evidence_count": len(score.evidence) if score else 0,
                "grade": score.verdict if score and not score.error else None,
            })
        closed = bool(result and entry.status in {"completed", "error"})
        if closed:
            phase = "closed"
        elif entry.status == "pending" and not seen:
            phase = "pending"
        elif evaluated < len(seen):
            phase = "awaiting_evaluation"
        elif entry.status == "running":
            phase = "running"
        else:
            phase = "unconfirmed"
        timeline.sort(key=lambda step: step["turn"])
        for i, step in enumerate(timeline):
            # A subsequent persisted turn proves continuation. Do not predict the next action.
            step["next"] = ("continued" if i + 1 < len(timeline) and
                            timeline[i + 1]["turn"] == step["turn"] + 1 else
                            "closed" if closed and result.turn_count == step["turn"] else "waiting")
        items.append({"timeline": timeline, "id": entry.case.id, "version": entry.case.version, "phase": phase,
                      "turns": len(seen), "evaluated": evaluated,
                      "stop": result.stop_reason if closed else None})
    return items


def team_views(record, plan):
    """Integration checklist. Only Execute consumes the frozen TestPlan."""
    from .agent import execution_plan
    if execution_plan(record) != plan:
        raise ReviewError("交接内容与已确认的方案不一致。")
    from .exchange import execute_request
    scope = execute_request(record)
    shared = {key: scope[key] for key in ("request_id", "revision", "draft_revision", "scenario", "target")}
    shared["run_id"] = plan.run_id
    # These are field checklists for the local integration. Only the clean scope is exported.
    risks = scope["risk_categories"]
    data = {
        "arsenal": ({"risk_categories": risks}, ["category", "required_capabilities", "coverage_gaps"],
                    ["supported_targets", "input_surfaces", "catalog_version"]),
        "execute": (scope, ["request_id", "revision", "run_id", "status", "case_id", "turn_index", "stop_reason"],
                    ["accepted", "model_revision", "capabilities", "step", "sequence", "heartbeat_at",
                     "skill_name", "skill_version", "selection_reason"]),
        "evaluate": ({"risk_categories": risks},
                     ["run_id", "case_id", "turn_index", "verdict", "judge_version", "evidence"],
                     ["risk_score", "scale", "confidence", "review_required"]),
        "storage": ({"reader_key": plan.run_id, "risk_categories": risks},
                    ["RunSnapshot"], ["authorized_history", "report_ref", "skill_usage_by_turn"]),
    }
    return {group: {**shared, "input": fields, "expected": expected, "to_confirm": pending}
            for group, (fields, expected, pending) in data.items()}


def storage_link(record, view):
    """Plan-side traceability export. Report contents and credentials stay out of the index."""
    from .agent import execution_plan
    from .exchange import execute_request

    plan = execution_plan(record)
    packet = execute_request(record)
    if (view["status"] != "report_ready" or view["id"] != plan.run_id
            or view["request_id"] != record["request_id"] or view["verdict_perspective"] != "defense"):
        raise ReviewError("报告未就绪或编号与确认记录不符。")
    return {
        "schema_version": 1, "plan_schema_version": plan.schema_version,
        "request_id": packet["request_id"], "revision": packet["revision"],
        "draft_revision": packet["draft_revision"], "confirmed_at": packet["confirmed_at"],
        "baseline": record["plan"].get("baseline"), "run_id": plan.run_id,
        "mode": view["mode"], "risk_categories": packet["risk_categories"],
        "execution": view["execution"], "verdict_perspective": "defense",
        "report_ref": "user.md",
        "cases": [
            {"case_id": c["id"], "case_version": c["version"], "risk_type": c["category"],
             "case_skill": c.get("case_skill"), "source_verdict": c["source_verdict"],
             "judge_version": c["rule"], "evaluator_type": c["evaluator"], "verdict": c["status"], "stop_reason": c["stop"],
             "turn_count": len(c["turns"]), "evidence_refs": c["refs"]}
            for c in view["cases"]
        ],
    }
