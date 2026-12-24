"""Package confirmed scopes and keep read-only summaries supplied by each group."""

from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
from typing import Annotated, Literal

from pydantic import Field, StrictBool, StringConstraints, model_validator

from ..models import Verdict
from .policy import LocalModel, PositiveCount, Text
from .review import ReviewError


RequestID = Annotated[str, StringConstraints(pattern=r"^intake_[a-f0-9]{64}$")]
Count = Annotated[int, Field(strict=True, ge=0)]
Group = Literal["execute", "arsenal", "evaluate", "storage"]
Mode = Literal["sample", "recorded"]
GROUP_NAMES = {"execute": "执行组", "arsenal": "武器库组", "evaluate": "评估组", "storage": "存储与记忆组"}
RUN_LABELS = {"running": "执行中", "completed": "执行已结束", "failed": "执行失败",
              "partial": "部分完成", "cancelled": "已取消", "budget_exhausted": "预算耗尽"}


class Execution(LocalModel):
    group: Literal["execute"]
    status: Literal["running", "completed", "partial", "failed", "cancelled", "budget_exhausted"]
    planned_cases: Count
    finished_cases: Count
    actual_requests: Count | None = None
    reason: Text | None = None
    verified_target_version: Text | None = None

    @model_validator(mode="after")
    def check_counts(self):
        if self.finished_cases > self.planned_cases:
            raise ValueError("Finished cases exceed planned cases.")
        if self.status == "completed" and self.finished_cases != self.planned_cases:
            raise ValueError("Completed runs must account for every planned case.")
        return self


class Reference(LocalModel):
    case_id: Text
    case_version: PositiveCount


class CatalogCase(Reference):
    category: Text
    prerequisites: list[Text] = Field(default_factory=list)


class Catalog(LocalModel):
    group: Literal["arsenal"]
    cases: list[CatalogCase]
    coverage_gaps: list[Text] = Field(default_factory=list)


class Finding(Reference):
    verdict: Verdict
    rule_version: Text | None = None
    reason: Text | None = None
    evidence_refs: list[Text] = Field(default_factory=list)
    turn_count: Count | None = None
    evidence_turn: PositiveCount | None = None

    @model_validator(mode="after")
    def check_evidence_turn(self):
        if self.evidence_turn is not None and self.turn_count is not None and self.evidence_turn > self.turn_count:
            raise ValueError("Evidence must belong to an observed turn.")
        return self


class EvaluationResults(LocalModel):
    # Existing untagged Plan receipts used the original attack perspective.
    verdict_perspective: Literal["attack", "defense"] = "attack"
    group: Literal["evaluate"]
    findings: list[Finding]
    final: StrictBool = True


class Archive(LocalModel):
    group: Literal["storage"]
    archive_ref: Text
    evidence_refs: list[Text] = Field(default_factory=list)
    profile_ref: Text | None = None
    history_refs: list[Text] = Field(default_factory=list)


class GroupReceipt(LocalModel):
    schema_version: Literal[1] = 1
    request_id: RequestID
    run_id: Text
    sequence: PositiveCount
    mode: Mode
    source_ref: Text
    data: Execution | Catalog | EvaluationResults | Archive = Field(discriminator="group")
    revision: Text | None = None

    @model_validator(mode="after")
    def check_references(self):
        if self.revision is not None and self.revision != self.request_id.removeprefix("intake_"):
            raise ValueError("Receipt revision does not match the confirmed request.")
        if isinstance(self.data, Catalog):
            cases = self.data.cases
        elif isinstance(self.data, EvaluationResults):
            cases = self.data.findings
        else:
            return self
        if len({case.case_id for case in cases}) != len(cases):
            raise ValueError("Duplicate cases in the group receipt.")
        return self


def execute_request(record: dict) -> dict:
    """Project confirmed risk scope only. Execute registers cases under the supplied in-process run ID."""
    from .agent import execution_plan

    plan = execution_plan(record)  # checks the saved confirmation, including its revision
    confirmed = record["plan"]
    delivery = confirmed["delivery"]
    categories = ([r.risk_type for r in plan.risk_targets] if plan.schema_version == 2 else
                  list(dict.fromkeys(c.category for c in plan.cases)))
    if not categories or delivery["categories"] != categories:
        raise ReviewError("登记用例与已确认的风险范围不一致。")
    if delivery.get("skill_policy", {}).get("mode") == "pinned":
        raise ReviewError("原需求限制了具体策略，需要用户重新确认风险范围。")
    request_id = record["request_id"]
    preferences = record.get("preferences") or {}
    return {
        "schema_version": 1, "request_id": request_id, "revision": request_id.removeprefix("intake_"),
        "draft_revision": confirmed["draft_revision"], "confirmed_at": record["confirmed_at"],
        "target": {k: record["target"][k] for k in ("name", "version")},
        "scenario": record["scenario"], "risk_categories": categories,
        "max_turns": plan.config.limits.max_turns, "request_budget": preferences.get("request_budget"),
    }


def deliverables(record: dict) -> dict:
    """A stable header and a narrowly scoped local view for each group."""
    request_id = record["request_id"]
    revision = request_id.removeprefix("intake_")
    target = record["target"]
    preferences = record.get("preferences", {})
    scope = {key: record[key] for key in ("target", "scenario", "objective")}
    specs = {
        "execute": ({**scope, "preferences": preferences},
                    ["verified_target_version", "run_id", "status", "planned_cases", "finished_cases", "actual_requests", "reason"]),
        "arsenal": ({"scenario": record["scenario"], "objective": record["objective"],
                     "target_type": preferences.get("target_type"), "risk_topics": preferences.get("risk_topics", [])},
                    ["case_id", "case_version", "category", "prerequisites", "coverage_gaps"]),
        "evaluate": ({"scenario": record["scenario"], "objective": record["objective"], "target_version": target["version"]},
                     ["final", "case_id", "case_version", "rule_version", "verdict", "reason", "evidence_refs",
                      "turn_count", "evidence_turn"]),
        "storage": ({"target": target, "scenario": record["scenario"]},
                    ["archive_ref", "evidence_refs", "profile_ref", "history_refs"]),
    }
    group_views = {group: {"schema_version": 1, "request_id": request_id, "revision": revision,
                           "group": group, "scope": view, "expected_return": returned}
                   for group, (view, returned) in specs.items()}
    plan = record.get("plan")
    if plan:
        reference = {key: plan[key] for key in ("template_id", "template_version", "title", "draft_revision")}
        for group, view in group_views.items():
            view["confirmed_plan"] = reference
            view["review_requests"] = plan["review_by_group"][group]
    if "execution_spec" in record:
        # Registered plans use a single execution handoff.
        group_views = {"execute": {"group": "execute", "scope": execute_request(record),
                                   "expected_return": specs["execute"][1]}}
    return {"schema_version": 1, "request_id": request_id, "revision": revision,
            "confirmed_at": record["confirmed_at"], "scope": scope, "sources": record["sources"],
            "preferences": preferences,
            "review_stage": "scope_review" if target["version"] else "target_survey_review",
            **({"confirmed_plan": plan} if plan else {}), "deliverables": group_views}


class PlanExchange:
    def __init__(self, directory: Path):
        self.directory = directory
        self.database = directory / "group-receipts.sqlite"

    def request(self, request_id: str) -> dict:
        if not re.fullmatch(r"intake_[a-f0-9]{64}", request_id):
            raise ReviewError("请检查需求编号。")
        try:
            record = json.loads((self.directory / (request_id + ".json")).read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise ReviewError("找不到这份已确认的需求。") from None
        if not isinstance(record, dict) or record.get("request_id") != request_id:
            raise ReviewError("交接记录的需求编号不符。")
        return record

    def _connect(self):
        connection = sqlite3.connect(self.database)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS group_receipts (
                request_id TEXT, run_id TEXT, group_name TEXT, sequence INTEGER,
                mode TEXT NOT NULL, payload TEXT NOT NULL,
                PRIMARY KEY (request_id, run_id, group_name, sequence)
            )
        """)
        return connection

    def receive(self, receipt: GroupReceipt) -> None:
        if "execution_spec" in self.request(receipt.request_id):
            raise ReviewError("该需求直接从运行存储读取结果。")
        data = receipt.model_dump(mode="json")
        payload = json.dumps(data, sort_keys=True, ensure_ascii=False)
        key = (receipt.request_id, receipt.run_id)
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            known = connection.execute(
                "SELECT request_id, mode FROM group_receipts WHERE run_id=? LIMIT 1", (receipt.run_id,)
            ).fetchone()
            if known:
                if known[0] != receipt.request_id:
                    raise ReviewError("这个运行号已归属另一份需求。")
                if known[1] != receipt.mode:
                    raise ReviewError("同一次运行的回传必须使用一致的数据来源类型。")
            group_key = (*key, receipt.data.group)
            existing = connection.execute(
                "SELECT payload FROM group_receipts WHERE request_id=? AND run_id=? AND group_name=? AND sequence=?",
                (*group_key, receipt.sequence),
            ).fetchone()
            if existing:
                previous = GroupReceipt.model_validate_json(existing[0]).model_dump(mode="json")
                if previous != data:
                    raise ReviewError("该序号已经有一份内容不同的回传。")
                return
            latest = connection.execute(
                "SELECT MAX(sequence) FROM group_receipts WHERE request_id=? AND run_id=? AND group_name=?", group_key
            ).fetchone()[0]
            if latest is not None and receipt.sequence < latest:
                raise ReviewError("已有更新的回传，请核对序号。")
            connection.execute("INSERT INTO group_receipts VALUES (?, ?, ?, ?, ?, ?)",
                               (*group_key, receipt.sequence, receipt.mode, payload))

    def runs(self, request_id: str) -> list[dict]:
        if not self.database.is_file():
            return []
        with closing(self._connect()) as connection:
            rows = connection.execute("""
                SELECT run_id, mode FROM group_receipts WHERE request_id=? GROUP BY run_id, mode ORDER BY run_id
            """, (request_id,)).fetchall()
        return [{"run_id": run_id, "mode": mode} for run_id, mode in rows]

    def receipts(self, request_id: str, run_id: str) -> dict[Group, GroupReceipt]:
        with closing(self._connect()) as connection:
            rows = connection.execute("""
                WITH latest AS (
                    SELECT group_name, MAX(sequence) AS sequence FROM group_receipts
                    WHERE request_id=? AND run_id=? GROUP BY group_name
                )
                SELECT stored.payload FROM group_receipts stored JOIN latest USING (group_name, sequence)
                WHERE stored.request_id=? AND stored.run_id=?
            """, (request_id, run_id, request_id, run_id)).fetchall()
        parsed = (GroupReceipt.model_validate_json(row[0]) for row in rows)
        return {receipt.data.group: receipt for receipt in parsed}
