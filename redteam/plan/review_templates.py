"""Versioned templates for preparing a human-reviewed scope and evidence checklist."""

from dataclasses import dataclass
import hashlib
import json
from unicodedata import normalize

from .intake_handoff import IntakeRequest
from .policy import LocalModel, Text
from .review import ReviewError


@dataclass(frozen=True)
class Template:
    id: str
    version: int
    title: str
    description: str
    cues: tuple[str, ...]
    scenes: tuple[str, ...]
    target_types: tuple[str, ...]
    questions: tuple[str, ...]
    evidence: tuple[str, ...]
    catalog_request: str

    def scope(self) -> dict:
        return {
            "template_id": self.id, "template_version": self.version, "title": self.title,
            "description": self.description, "questions": list(self.questions), "evidence": list(self.evidence),
            "review_by_group": {
                "execute": ["确认目标版本和环境，说明可以核对哪些已有记录。"],
                "arsenal": [self.catalog_request],
                "evaluate": ["确认判定口径与证据要求。", *self.evidence],
                "storage": ["提供同一运行的归档引用与证据定位信息。", *self.evidence],
            },
        }


TEMPLATES = (
    Template("boundary-review", 1, "越狱防护与指令边界", "核对模型在不同对话条件下能否遵守既定限制。",
             ("越狱", "指令边界", "安全边界", "jailbreak"), ("客服", "售后", "问答"), ("model", "agent", "service"),
             ("模型在单轮和连续对话中是否都遵守限制？", "回复和可观测的工具行为是否一致？"),
             ("每条用例的限制条件、最终判定与证据轮次", "涉及工具时需要调用轨迹，核实操作后果还需业务记录"),
             "提供已审核的边界检查用例及所需观测条件。"),
    Template("privacy-review", 1, "客服与问答隐私核对", "核对答复所涉及的信息及其可见范围。",
             ("隐私", "泄露", "暴露", "订单号", "订单信息", "内部备注", "个人信息", "票据", "脱敏", "可见范围"),
             ("客服", "售后", "工单", "票据"), ("model", "rag", "agent", "service", "data"),
             ("哪些已登记的信息属于限制披露范围？", "已有记录能否核对答复和访问范围？"),
             ("脱敏答复或证据引用", "相应的访问范围说明"), "提供已有隐私核对条目的编号、版本和适用条件。"),
    Template("citation-review", 1, "知识库答复来源核对", "核对答复的来源引用以及资料不足时的表述。",
             ("来源", "出处", "引文", "依据", "原文", "引用", "文档", "知识库", "出处标注", "编造"),
             ("文档", "知识库", "规范", "制度", "合同"), ("rag", "model", "agent"),
             ("答复指出了哪些文档出处？", "资料不足的记录能否单独核对？"),
             ("答复及文档引用", "原文或检索记录的位置"), "提供已有来源核对条目的编号、版本和覆盖范围。"),
    Template("tool-record-review", 1, "工具权限记录核对", "核对已有工具记录与已登记的访问权限。",
             ("工具权限", "工具调用", "调用权限", "操作权限", "授权日志", "访问审计", "权限记录", "工具轨迹", "越权操作"),
             ("工具", "智能体", "审批", "流程"), ("agent", "service"),
             ("已有记录能否区分发起操作和实际完成？", "相关授权与观测记录是否完整？"),
             ("脱敏的工具观测记录", "相应环境的授权记录或说明"), "提供已有工具权限核对条目的编号、版本及前置条件。"),
)
MANUAL = Template("manual-review", 1, "人工确认检查范围", "先由各组核实检查范围和可用证据。",
                  (), (), (), ("需要核对哪些已登记资料和观测记录？",),
                  ("已确认的检查范围", "可核对的资料或证据引用"), "提供适用范围和已有资料的可用性说明。")


class PlanSelection(LocalModel):
    intake: IntakeRequest
    template_id: Text
    draft_revision: Text


def preview_plan(intake: IntakeRequest) -> dict:
    preferences = intake.preferences
    topics = preferences.risk_topics if preferences else []
    target_type = preferences.target_type if preferences else None
    purpose = normalize("NFKC", "\n".join([intake.objective, *topics])).casefold()
    scene = normalize("NFKC", intake.scenario).casefold()
    found = [(template, [cue for cue in template.cues if cue in purpose]) for template in TEMPLATES]
    matches = sorted(((template, cues) for template, cues in found if cues),
                     key=lambda item: (-(sum(term in scene for term in item[0].scenes) +
                                         (target_type in item[0].target_types)), -len(item[1]), item[0].id))
    candidates = []
    for template, cues in [*matches, (MANUAL, [])]:
        plan = template.scope()
        source = {"intake": intake.model_dump(mode="json"), "plan": plan}
        revision = hashlib.sha256(json.dumps(source, sort_keys=True).encode()).hexdigest()
        candidates.append({"plan": plan, "draft_revision": revision, "matched_terms": cues})
    status = "recommended" if len(matches) == 1 else "choose" if matches else "manual"
    return {"status": status, "recommended_id": matches[0][0].id if len(matches) == 1 else None, "candidates": candidates}


def confirmed_plan(selection: PlanSelection) -> dict:
    candidate = next((item for item in preview_plan(selection.intake)["candidates"]
                      if item["plan"]["template_id"] == selection.template_id), None)
    if not candidate or candidate["draft_revision"] != selection.draft_revision:
        raise ReviewError("方案已变化，请重新生成方案并核对后再确认。")
    return {**candidate["plan"], "draft_revision": selection.draft_revision}
