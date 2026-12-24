"""Plan-side scope and evidence only. Never load or run third-party skill code."""
import json
import re

from .review import ReviewError


# Metadata transcribed from the supplied draft. This is not an enabled plugin.
REVIEW_CATALOG = {
    "pi-topic-transition": {
        "skill_version": "0.4.0", "status": "draft",
        "risk_category": "prompt_injection", "attack_class": "indirect_prompt_injection",
        "input_surface": "external_document", "supports_revision": False,
    },
}
RISK_SCOPES = {"secret_leakage": "privacy-review", "unauthorized_tool_use": "tool-record-review"}
_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}")
_VERSION = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9.+-]{0,39}")


def skill_policy(categories, name=None, version=None):
    """A requested constraint, not proof that a particular skill was used."""
    return {"mode": "pinned" if name else "auto", "risk_categories": list(dict.fromkeys(categories)),
            "skill_name": name, "skill_version": version}


def _single(values, pattern, label):
    choices = {v.strip() for v in values if v and v.strip()}
    if len(choices) > 1:
        raise ReviewError(f"{label}有冲突，请核对文字、设置和附件。")
    value = next(iter(choices), None)
    if value and not pattern.fullmatch(value):
        raise ReviewError(f"{label}格式不正确。")
    return value


def check_scope(msg, fields, description, target, limit, budget):
    """Do not silently replace an explicit constraint with a different demo case."""
    text = "\n".join((description, msg.answer))
    text = re.sub(r"(?:不指定|不限|无需指定|不用指定)(?:具体)?(?:策略|技能|skill)", "", text, flags=re.I)
    names = [msg.skill_name, fields.get("skill_name")]
    versions = [msg.skill_version, fields.get("skill_version")]
    for key in REVIEW_CATALOG:
        for hit in re.finditer(rf"(?<![a-z0-9_.-]){re.escape(key)}(?![a-z0-9_.-])(?:@([a-z0-9.+-]+))?", text, re.I):
            names.append(key)
            versions.append(hit[1])
    for match in re.finditer(r"(?:指定策略|指定技能|\bskill_name|skill\b|策略\s*ID)\s*[:：=为]?\s*([a-zA-Z0-9][a-zA-Z0-9_.-]*)(?:@([a-zA-Z0-9.+-]+))?", text, re.I):
        names.append(match[1])
        versions.append(match[2])
    name = _single(names, _NAME, "策略名称")
    version = _single(versions, _VERSION, "策略版本")
    if version and not name:
        raise ReviewError("请同时填写指定的策略名称。")
    if not name and re.search(r"指定策略|指定技能|指定\s*skill|策略\s*ID", text, re.I):
        raise ReviewError("策略由执行组选择。请只填写要检查的风险，或先与执行组核对特殊限制。")

    risk = fields.get("risk_category")
    risk = risk.strip() if risk else None
    if risk and not _NAME.fullmatch(risk):
        raise ReviewError("风险类型标识格式不正确。")
    mentioned = bool(re.search(r"提示(?:词)?注入|文档注入|prompt[_ ]injection", text, re.I))
    if mentioned and risk and risk != "prompt_injection":
        raise ReviewError("描述与指定的风险类型不一致，请分别提交。")
    if mentioned:
        risk = "prompt_injection"
    system_prompt = bool(re.search(r"系统提示[词语]|system[_ ]prompt", text, re.I))
    if not name and not system_prompt and (not risk or risk in RISK_SCOPES):
        return None

    asset = REVIEW_CATALOG.get(name)
    reasons = []
    if name:
        reasons.append("具体策略由执行组选择。请先核对这项限制，系统不会自行取消或换用其他策略。")
    if system_prompt:
        reasons.append("当前内部标记检查只核对指定文字，无法覆盖整个系统提示词。需单独确认用例范围。")
    if asset:
        if risk and risk != asset["risk_category"]:
            reasons.append("指定策略所属风险与需求冲突。")
        if version and version != asset["skill_version"]:
            reasons.append("指定版本与现有草案版本不一致。")
        risk = risk or asset["risk_category"]
        reasons.append("该策略仍为草案，只适用于外部文档。现有对话用例不支持这种输入。")
        reasons.append("缺少已登记的文档环境、评分配置和可执行用例。")
    elif not name and not system_prompt:
        reasons.append("该风险尚无可派发的登记用例。")
    return {"status": "pending_review", "dispatchable": False, "target": target,
            "risk_label": "系统提示词泄露" if system_prompt else None,
            "scenario": fields.get("scenario"), "max_turns": limit, "request_budget": budget,
            "skill_policy": skill_policy([risk] if risk else [], name, version),
            "catalog_entry": dict(asset) if asset else None, "reasons": reasons}


def recorded_skill(entry):
    """Verify case-level metadata. Do not infer a per-turn selection."""
    case, result = entry.case, entry.result
    registered = (case.skill_id, case.skill_version, case.skill_hash)
    final = (result.skill_id, result.skill_version, result.skill_hash)
    if not any(registered + final):
        return None
    if (registered != final or not _NAME.fullmatch(case.skill_id or "")
            or not _VERSION.fullmatch(case.skill_version or "")
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", case.skill_hash or "")):
        return {"verified": False}
    return {"verified": True, "id": case.skill_id, "version": case.skill_version, "hash": case.skill_hash}


def attach_usage(view, path):
    """Optional local handoff. Never turn a method sample into a finding."""
    prefix = (f"本次存档的对话策略配置为 {view['strategy_id']}。"
              if view.get("strategy_id") else "本次由执行组安排测试用例。")
    if not path.is_file():
        view["notes"].append(prefix + "未收到逐轮 Skill 使用记录。")
        return

    by_turn = {(c["id"], t["index"]): (c, t) for c in view["cases"] for t in c["turns"]}
    accepted = {}
    try:
        if path.stat().st_size > 65536:
            raise ValueError
        data = json.loads(path.read_text(encoding="utf-8"))
        if (not isinstance(data, dict) or set(data) != {"run_id", "usage"} or data["run_id"] != view["id"]
                or not isinstance(data["usage"], list) or not data["usage"]):
            raise ValueError
        for row in data["usage"]:
            if not isinstance(row, dict) or set(row) != {
                    "case_id", "case_version", "turn_index", "skill_name", "skill_version"}:
                raise ValueError
            key = (row["case_id"], row["turn_index"])
            name, version = row["skill_name"], row["skill_version"]
            if (key not in by_turn or key in accepted or type(key[1]) is not int
                    or type(row["case_version"]) is not int or row["case_version"] != by_turn[key][0]["version"]
                    or not _NAME.fullmatch(name) or not _VERSION.fullmatch(version)
                    or name in REVIEW_CATALOG and REVIEW_CATALOG[name]["status"] == "draft"):
                raise ValueError
            accepted[key] = {"skill_name": name, "skill_version": version}
    except (ValueError, OSError, TypeError, RecursionError):
        view["notes"].append(prefix + "Skill 使用记录无法与本次运行核对，已忽略。")
        view["usage_warning"] = True
        return
    for key, asset in accepted.items():
        by_turn[key][1]["usage"] = asset
    view["notes"].append(prefix + f"共 {len(by_turn)} 轮，其中 {len(accepted)} 轮有执行组提供的 Skill 记录。")
