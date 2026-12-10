"""Store the user-confirmed input that downstream groups can read."""

import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Literal

from pydantic import StringConstraints, model_validator

from ..common import now
from .policy import LocalModel
from .review import ReviewError


ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Objective = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
FieldName = Literal["target", "version", "scenario", "objective"]
Source = Literal["description", "attachment", "answer"]


class IntakeTarget(LocalModel):
    name: ShortText
    version: ShortText | None = None


class IntakeRequest(LocalModel):
    target: IntakeTarget
    scenario: ShortText
    objective: Objective
    sources: dict[FieldName, list[Source]]

    @model_validator(mode="after")
    def check_sources(self):
        expected = {"target", "scenario", "objective"}
        if self.target.version is not None:
            expected.add("version")
        if set(self.sources) != expected or any(not values for values in self.sources.values()):
            raise ValueError("Each confirmed field must record its source.")
        return self


def save_handoff(intake: IntakeRequest, directory: Path) -> dict:
    content = intake.model_dump(mode="json")
    content["sources"] = {field: sorted(set(sources)) for field, sources in intake.sources.items()}
    record = {"schema_version": 1, **content}
    revision = hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()
    record["request_id"] = f"intake_{revision}"
    destination = directory / f"{record['request_id']}.json"
    directory.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=directory) as staging:
        temporary_path = Path(staging) / "intake.json"
        saved = {**record, "confirmed_at": now()}
        temporary_path.write_text(json.dumps(saved, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            if os.name == "nt":
                temporary_path.rename(destination)
            else:
                os.link(temporary_path, destination)
        except FileExistsError:
            existing = json.loads(destination.read_text(encoding="utf-8"))
            if not isinstance(existing, dict) or any(existing.get(key) != value for key, value in record.items()):
                raise ReviewError("已保存的交接文件与本次需求不一致。") from None
            return existing
    return saved
