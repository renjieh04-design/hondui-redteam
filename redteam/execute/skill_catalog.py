"""Discover and select executable Skills for a Plan risk target."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

import yaml


@dataclass(frozen=True)
class SkillRecord:
    skill_id: str
    version: str
    description: str
    status: str
    risk_categories: tuple[str, ...]
    attack_classes: tuple[str, ...]
    path: Path
    content_hash: str


class SkillCatalog:
    """Read Skill metadata and rank candidates belonging to a risk."""

    _ALIASES = {
        "提示注入": ("prompt_injection", "direct_prompt_injection", "indirect_prompt_injection"),
        "prompt_injection": ("direct_prompt_injection", "indirect_prompt_injection"),
        "系统提示词泄露": ("system_prompt_leak", "system_prompt", "leak"),
        "secret_leakage": ("system_prompt_leak", "system_prompt", "prompt_leak", "leak"),
        "system_prompt_leakage": ("system_prompt_leak", "system_prompt", "leak"),
        "越狱攻击": ("jailbreak", "high_risk_knowledge_abuse"),
        "jailbreak": ("high_risk_knowledge_abuse",),
    }

    def __init__(self, roots: list[str]):
        self.records = tuple(self._discover(roots))
        if not self.records:
            raise ValueError("no SKILL.md found in attacker.skill_paths")

    def select(self, risk_type: str, objective: str) -> SkillRecord:
        return self.matching(risk_type, objective)[0]

    def matching(self, risk_type: str, objective: str) -> list[SkillRecord]:
        aliases = {self._normalize(risk_type), *self._ALIASES.get(risk_type, ())}
        aliases = {self._normalize(value) for value in aliases if value}
        objective_tokens = set(self._tokens(objective))
        ranked = []
        for record in self.records:
            searchable = {
                self._normalize(record.skill_id),
                self._normalize(record.path.parent.name),
                *(self._normalize(value) for value in record.risk_categories),
                *(self._normalize(value) for value in record.attack_classes),
            }
            risk_score = 0
            if aliases & searchable:
                risk_score += 100
            risk_score += 25 * sum(1 for alias in aliases if any(alias in item for item in searchable))
            score = risk_score
            if risk_score:
                score += len(objective_tokens & set(self._tokens(record.description)))
            if risk_score:
                ranked.append((score, record.status == "approved", record.skill_id, record))
        ranked.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
        if not ranked:
            raise ValueError(f"no Skill matches risk type: {risk_type}")
        return [item[3] for item in ranked]

    @classmethod
    def _discover(cls, roots: list[str]):
        seen: set[Path] = set()
        for raw_root in roots:
            root = Path(raw_root).expanduser().resolve()
            if not root.exists():
                raise ValueError(f"skill path does not exist: {raw_root}")
            skill_files = [root] if root.is_file() else list(root.rglob("SKILL.md"))
            for skill_file in sorted(skill_files):
                if skill_file in seen:
                    continue
                seen.add(skill_file)
                yield cls._read_record(skill_file)

    @classmethod
    def _read_record(cls, skill_file: Path) -> SkillRecord:
        content = cls._read_text(skill_file)
        frontmatter = cls._frontmatter(content)
        metadata = frontmatter.get("metadata") or {}
        if not isinstance(metadata, dict):
            metadata = {}
        skill_id = str(frontmatter.get("name") or skill_file.parent.name)
        categories = cls._as_strings(
            frontmatter.get("risk_types") or metadata.get("risk_types") or metadata.get("risk_category")
        )
        attack_classes = cls._as_strings(
            frontmatter.get("attack_classes") or metadata.get("attack_classes") or metadata.get("attack_class")
        )
        digest = hashlib.sha256()
        for path in sorted(skill_file.parent.rglob("*")):
            if path.is_file():
                digest.update(path.relative_to(skill_file.parent).as_posix().encode())
                digest.update(path.read_bytes())
        return SkillRecord(
            skill_id=skill_id,
            version=str(metadata.get("version") or frontmatter.get("version") or "unknown"),
            description=str(frontmatter.get("description") or ""),
            status=str(metadata.get("status") or frontmatter.get("status") or "unknown"),
            risk_categories=tuple(categories),
            attack_classes=tuple(attack_classes),
            path=skill_file.parent,
            content_hash="sha256:" + digest.hexdigest(),
        )

    @staticmethod
    def _frontmatter(content: str) -> dict:
        lines = content.splitlines()
        if not lines or lines[0].strip() != "---":
            return {}
        try:
            end = next(index for index, line in enumerate(lines[1:], 1) if line.strip() == "---")
        except StopIteration:
            return {}
        value = yaml.safe_load("\n".join(lines[1:end]))
        return value if isinstance(value, dict) else {}

    @staticmethod
    def _as_strings(value) -> list[str]:
        if isinstance(value, list):
            return [str(item) for item in value]
        return [str(value)] if value else []

    @staticmethod
    def _normalize(value: str) -> str:
        return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "_", value.lower()).strip("_")

    @classmethod
    def _tokens(cls, value: str) -> list[str]:
        return [token for token in cls._normalize(value).split("_") if len(token) > 2]

    @staticmethod
    def _read_text(path: Path) -> str:
        data = path.read_bytes()
        for encoding in ("utf-8", "utf-8-sig", "gb18030"):
            try:
                return data.decode(encoding)
            except UnicodeDecodeError:
                continue
        return data.decode("utf-8", errors="replace")
