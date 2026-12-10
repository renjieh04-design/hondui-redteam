"""Turn supported local inputs into a draft for human review."""

import re
from pathlib import Path

import yaml

from .review import ReviewError

QUESTIONS = {
    "target": "要检查哪个已登记的模型或应用？",
    "target_version": "目标使用哪个版本？",
    "scenario": "本次检查用于什么场景？",
    "objective": "想检查什么，或者希望使用哪些固定用例？",
    "case_ids": "要选择哪些固定用例？",
    "max_turns": "每条用例最多几轮？",
    "request_budget": "本次最多允许多少次目标请求？",
}
LABELS = {
    "目标": "target", "目标名称": "target", "模型": "target",
    "目标版本": "target_version", "版本": "target_version",
    "场景": "scenario", "检查项": "objective", "范围": "objective", "测试范围": "objective",
    "用例": "case_ids", "用例编号": "case_ids",
    "轮数": "max_turns", "最大轮数": "max_turns",
    "预算": "request_budget", "请求预算": "request_budget",
    **{field: field for field in QUESTIONS},
}
COUNTS = {"max_turns", "request_budget"}
DIGITS = dict(zip("零一二三四五六七八九", range(10))) | {"两": 2}
NUMBER = r"-?[0-9]+|[零一二两三四五六七八九十]+"
PHRASES = {
    "target": r"(?:模型|应用|智能体)[ \t]*(?:[`“\"]([^`”\"\n]+)[`”\"]|([A-Za-z0-9][A-Za-z0-9_.-]*))",
    "target_version": r"版本(?:为|是|[：:])?\s*([A-Za-z0-9][A-Za-z0-9_.-]*)",
    "scenario": r"在([^，。,；;\n]{1,24}?)场景",
    "objective": r"(?:检查|验证|核对)([^，。,；;！？?\n]{2,160})",
    "case_ids": r"(?:使用|选择|只用)用例\s*([A-Za-z0-9_.-]+(?:\s*[、,，]\s*[A-Za-z0-9_.-]+)*)",
    "max_turns": rf"最多\s*({NUMBER})\s*轮",
    "request_budget": rf"预算\s*({NUMBER})\s*次",
}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}


def _count(value: object, field: str) -> int:
    if isinstance(value, str):
        value = re.sub(r"[轮次]$", "", value.strip()).strip()
        if len(value) <= 9 and re.fullmatch(r"[0-9]+", value):
            value = int(value)
        elif value in DIGITS:
            value = DIGITS[value]
        elif match := re.fullmatch(r"([一二两三四五六七八九])?十([一二三四五六七八九])?", value):
            value = DIGITS.get(match[1], 1) * 10 + DIGITS.get(match[2], 0)
    if type(value) is not int or value <= 0:
        raise ReviewError(f"{field} 必须是正整数。")
    return value


def _normalize(field: str, value: object) -> str | int | list[str] | None:
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip().rstrip("。！？!?").strip()
        if not value:
            return None
    if field in COUNTS:
        return _count(value, field)
    if field == "case_ids":
        if isinstance(value, str):
            values = re.split(r"[、,，\s]+", value.strip("[] "))
        elif isinstance(value, list):
            values = value
        else:
            raise ReviewError("case_ids 必须是用例编号或编号列表。")
        if not all(isinstance(item, str) and item.strip() for item in values):
            raise ReviewError("case_ids 中的用例编号必须是非空文本。")
        return list(dict.fromkeys(item.strip() for item in values)) or None
    if not isinstance(value, str):
        raise ReviewError(f"{field} 必须是文本。")
    return value


def _text_fields(text: str, *, labelled_only: bool = False) -> list[tuple[str, str]]:
    fields = []
    for clause in re.split(r"[\n；;。]", text):
        line = clause.strip().removeprefix("- ").replace("：", ":", 1)
        label, separator, value = line.partition(":")
        field = LABELS.get(label.strip().lower())
        if separator and field:
            fields.append((field, value))
            continue
        if labelled_only:
            continue
        for field, pattern in PHRASES.items():
            for match in re.finditer(pattern, clause):
                value = next(group for group in match.groups() if group is not None)
                fields.append((field, value))
    return fields


def _yaml_fields(text: str) -> list[tuple[str, object]]:
    try:
        data = yaml.safe_load(text)
    except (yaml.YAMLError, OSError, ValueError, OverflowError, RecursionError, LookupError,
            AttributeError, TypeError):
        raise ReviewError("请检查需求 YAML 的格式。") from None
    if data is None:
        return []
    if not isinstance(data, dict):
        raise ReviewError("YAML 需求应为键值映射。")
    fields = [(field, data[field]) for field in QUESTIONS if field in data and field != "target"]
    target = data.get("target")
    if isinstance(target, dict):
        fields.extend([("target", target.get("id") or target.get("name")),
                       ("target_version", target.get("version"))])
    else:
        fields.append(("target", target))
    for section, field in (("tests", "case_ids"), ("limits", "max_turns")):
        if isinstance(data.get(section), dict):
            fields.append((field, data[section].get(field)))
    return fields


def _read_yaml(path: Path) -> list[tuple[str, object]]:
    return _yaml_fields(path.read_text(encoding="utf-8-sig"))


def _attachment_fields(path: Path) -> list[tuple[str, object]]:
    suffix = path.suffix.lower()
    if suffix in IMAGE_SUFFIXES:
        if not path.is_file():
            raise FileNotFoundError
        # The submitter supplies a UTF-8 transcription alongside the image.
        path = path.with_name(path.name + ".txt")
    elif suffix not in {".txt", ".md", ".yaml", ".yml"}:
        return []
    if suffix in {".yaml", ".yml"}:
        return _read_yaml(path)
    return _text_fields(path.read_text(encoding="utf-8-sig"), labelled_only=True)


def prepare_draft(
    text: str | None, yaml_path: Path | None, attachments: list[Path], answers: list[str],
    *, yaml_text: str | None = None, attached_text: str | None = None,
) -> dict:
    """Combine field values, retaining source and surfacing unresolved conflicts."""
    values: dict[str, list[dict]] = {field: [] for field in QUESTIONS}
    questions = []

    def collect(fields: list[tuple[str, object]], source: str) -> bool:
        normalized = [
            (field, value) for field, raw in fields if (value := _normalize(field, raw)) is not None
        ]
        for field, value in normalized:
            choice = next((item for item in values[field] if item["value"] == value), None)
            if choice is None:
                values[field].append({"value": value, "sources": [source]})
            elif source not in choice["sources"]:
                choice["sources"].append(source)
        return bool(normalized)

    if text:
        collect(_text_fields(text), "text")
    if yaml_path is not None:
        collect(_read_yaml(yaml_path), f"yaml:{yaml_path.name}")
    if yaml_text is not None:
        collect(_yaml_fields(yaml_text), "yaml")
    if attached_text and not collect(_text_fields(attached_text, labelled_only=True), "attachment"):
        questions.append({"field": "attachment", "reason": "unavailable", "source": "attachment",
                          "prompt": "请按字段补充附件里的目标、版本或检查范围。"})
    for index, path in enumerate(attachments, 1):
        source = f"attachment:{index}:{path.name}"
        try:
            if collect(_attachment_fields(path), source):
                continue
        except (OSError, ValueError, yaml.YAMLError):
            # Report the source, without including raw attachment data in diagnostics.
            pass
        question = "请用文本补充附件里的目标、版本或测试范围。"
        if path.suffix.lower() in IMAGE_SUFFIXES:
            question = f"请确认图片存在，并提供同目录下的 {path.name}.txt 转写文件。"
        questions.append({"field": "attachment", "reason": "unavailable", "source": source,
                          "prompt": question})

    overrides = {}
    for answer in answers:
        field, separator, raw = answer.partition("=")
        if not separator or field not in QUESTIONS:
            raise ReviewError("补答格式为 --answer 字段名=值。")
        value = _normalize(field, raw)
        if value is None:
            raise ReviewError(f"{field} 的补答不能为空。")
        overrides[field] = value
        collect([(field, value)], "answer")

    draft = dict.fromkeys(QUESTIONS)
    sources = {}
    conflicts = set()
    for field, choices in values.items():
        if field in overrides:
            selected = next(item for item in choices if item["value"] == overrides[field])
        elif len(choices) > 1:
            conflicts.add(field)
            questions.append({"field": field, "reason": "conflict", "choices": choices,
                              "prompt": f"多个来源给出的值不一致。{QUESTIONS[field]}"})
            continue
        elif choices:
            selected = choices[0]
        else:
            continue
        draft[field] = selected["value"]
        sources[field] = selected["sources"]

    required = ("target", "target_version", "scenario", "max_turns", "request_budget")
    if not (draft["objective"] or draft["case_ids"] or conflicts & {"objective", "case_ids"}):
        required += ("objective",)
    for field in required:
        if draft[field] is None and field not in conflicts:
            questions.append({"field": field, "reason": "missing", "prompt": QUESTIONS[field]})
    return {"status": "needs_clarification" if questions else "pending_confirmation",
            "draft": draft, "sources": sources, "questions": questions}
