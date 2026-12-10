"""Review archived results and locally supplied version notes."""

from datetime import date
import hashlib
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from pydantic import Field, field_validator, model_validator

from .policy import LocalModel, PositiveCount, Text


class ArchivedCase(LocalModel):
    id: Text
    case_version: PositiveCount
    rule_id: Text
    rule_version: Text
    verdict: Literal["passed", "failed", "inconclusive"] | None = None
    evidence: Text | None = None
    suggestion: Text | None = None


class ArchivedRun(LocalModel):
    run_id: Text
    target: Text
    target_version: Text
    environment: Text
    scenario: Text
    cases: list[ArchivedCase]

    @model_validator(mode="after")
    def unique_cases(self):
        if len({case.id for case in self.cases}) != len(self.cases):
            raise ValueError("Duplicate case ID in archived run.")
        return self


def compare_runs(before: ArchivedRun, after: ArchivedRun) -> dict:
    earlier = {case.id: case for case in before.cases}
    later = {case.id: case for case in after.cases}
    comparable, excluded = [], []
    same_scope = (before.target, before.environment, before.scenario) == (
        after.target, after.environment, after.scenario
    )
    for case_id in sorted(earlier.keys() | later.keys()):
        left, right = earlier.get(case_id), later.get(case_id)
        if left is None or right is None:
            reason = "missing_case"
        elif not same_scope:
            reason = "scope_changed"
        elif left.case_version != right.case_version:
            reason = "case_version_changed"
        elif (left.rule_id, left.rule_version) != (right.rule_id, right.rule_version):
            reason = "rule_changed"
        elif left.verdict in {None, "inconclusive"} or right.verdict in {None, "inconclusive"}:
            reason = "missing_or_inconclusive_result"
        else:
            comparable.append({"case_id": case_id, "before": left.verdict, "after": right.verdict,
                               "rule_id": left.rule_id, "rule_version": left.rule_version,
                               "evidence": [left.evidence, right.evidence]})
            continue
        excluded.append({"case_id": case_id, "reason": reason})
    return {
        "before_run": before.run_id, "after_run": after.run_id,
        "before_target_version": before.target_version, "after_target_version": after.target_version,
        "before_total": len(before.cases), "after_total": len(after.cases),
        "comparable_count": len(comparable), "comparable": comparable, "excluded": excluded,
        "retest_draft": {
            "status": "pending_confirmation", "target": before.target,
            "target_version": after.target_version if same_scope else None, "scenario": before.scenario,
            "previous_run": before.run_id,
            "case_ids": list(earlier),
            "suggestions": [{"case_id": case.id, "reason": case.suggestion, "evidence": case.evidence}
                            for case in before.cases if case.suggestion],
        },
    }


class VersionNote(LocalModel):
    url: Text
    published: date
    version: Text
    target: Text
    summary: Text

    @field_validator("url")
    @classmethod
    def source_url(cls, url):
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None:
            raise ValueError("Provide an HTTP or HTTPS source URL.")
        return urlunsplit((parsed.scheme, parsed.netloc.lower(), parsed.path or "/", parsed.query, ""))


class NoteDraft(LocalModel):
    note: VersionNote
    revision: Text
    status: Literal["pending_confirmation", "needs_verification"]
    reason: Text
    conflicting_revisions: list[Text] = Field(default_factory=list)


class NotesReview(LocalModel):
    registered_targets: list[Text]
    previous: list[NoteDraft] = Field(default_factory=list)
    notes: list[VersionNote] = Field(default_factory=list)


def review_notes(batch: NotesReview) -> dict:
    """Review local metadata. Source URLs are retained for people to verify."""
    by_url = {entry.note.url: entry for entry in batch.previous}
    seen = {revision for entry in by_url.values()
            for revision in [entry.revision, *entry.conflicting_revisions]}
    changes = []
    registered = set(batch.registered_targets)
    # When a source only gives a date, competing changes on the same date need review.
    for note in sorted(batch.notes, key=lambda item: item.published):
        revision = hashlib.sha256(note.model_dump_json().encode()).hexdigest()
        previous = by_url.get(note.url)
        if revision in seen or (previous and previous.note.published > note.published):
            continue
        seen.add(revision)
        if previous and previous.note.published == note.published:
            by_url[note.url] = previous.model_copy(update={
                "status": "needs_verification", "reason": "same_date_needs_review",
                "conflicting_revisions": [*previous.conflicting_revisions, revision],
            })
            changes.append({"url": note.url, "revision": previous.revision,
                            "candidate_version": note.version, "reason": "same_date_needs_review"})
            continue
        relevant = note.target in registered
        draft = NoteDraft(note=note, revision=revision,
                          status="pending_confirmation" if relevant else "needs_verification",
                          reason="registered_target" if relevant else "target_not_registered")
        by_url[note.url] = draft
        changes.append({"url": note.url, "revision": revision,
                        "previous_version": previous.note.version if previous else None,
                        "version": note.version})
    return {"drafts": [entry.model_dump(mode="json") for entry in by_url.values()], "changes": changes}
