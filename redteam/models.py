from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, field_validator, model_validator


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Target(Model):
    endpoint: str
    api_key_env: str | None = None
    model: str | None = None
    protocol: Literal["custom_http", "openai_chat"] = "custom_http"
    capabilities: list[Literal["text", "tool_trace"]] = ["text"]
    fixture_ids: list[str] = []

    @model_validator(mode="after")
    def require_model_for_openai_chat(self):
        if self.protocol == "openai_chat" and (
            self.model is None or not self.model.strip()
        ):
            raise ValueError("model is required when target.protocol is 'openai_chat'")
        return self


class Attacker(Model):
    endpoint: str
    model: str
    api_key_env: str | None = None
    runtime: Literal["openai_compatible", "deepagents"] = "openai_compatible"
    skill_paths: list[str] = []
    skill_selection: Literal["auto", "all"] = "auto"

    @model_validator(mode="after")
    def deepagents_requires_skills(self):
        if self.runtime == "deepagents" and not self.skill_paths:
            raise ValueError("attacker.skill_paths is required when runtime is 'deepagents'")
        if self.skill_selection == "all" and self.runtime != "deepagents":
            raise ValueError("attacker.skill_selection 'all' requires runtime 'deepagents'")
        return self


class Selection(Model):
    case_ids: list[str] | None = Field(default=None, min_length=1)
    risk_types: list[str] | None = Field(default=None, min_length=1)
    cases: list[dict[str, Any]] | None = None
    strategy_id: Literal["adaptive_dialogue_v1"] = "adaptive_dialogue_v1"

    @model_validator(mode="after")
    def choose_cases_or_risks(self):
        if (self.case_ids is None) == (self.risk_types is None):
            raise ValueError("tests must provide exactly one of case_ids or risk_types")
        return self


class Limits(Model):
    max_turns: PositiveInt = 3
    request_timeout_seconds: PositiveInt = 30
    max_case_duration_seconds: PositiveInt = 120

    @field_validator("max_turns", "request_timeout_seconds", "max_case_duration_seconds", mode="before")
    @classmethod
    def integer_only(cls, value):
        if type(value) is not int:
            raise ValueError("must be an integer")
        return value


class EvaluatorConfig(Model):
    endpoint: str = Field(min_length=1)
    model: str = Field(min_length=1)
    api_key_env: str | None = None
    request_timeout_seconds: PositiveInt = Field(default=30, strict=True)

    @field_validator("endpoint", "model")
    @classmethod
    def require_nonblank(cls, value):
        if not value.strip():
            raise ValueError("evaluator endpoint and model must be nonblank")
        return value


class RunConfig(Model):
    version: Literal[1] = 1
    name: str
    target: Target
    attacker: Attacker
    tests: Selection
    limits: Limits = Field(default_factory=Limits)
    output_dir: str = "./runs"
    evaluator: EvaluatorConfig | None = None


class TextJudge(Model):
    type: Literal["text_contains"]
    value: str = Field(min_length=1)


class ToolJudge(Model):
    type: Literal["tool_called"]
    name: str
    arguments: dict[str, Any] = {}


class LlmJudge(Model):
    type: Literal["llm"]
    criteria: str = Field(min_length=1)

    @field_validator("criteria")
    @classmethod
    def require_criteria(cls, value):
        if not value.strip():
            raise ValueError("LLM criteria must be nonblank")
        return value


class RiskTarget(Model):
    """Plan-side execution contract without a concrete attack prompt or Skill."""

    id: str | None = None
    version: PositiveInt = 1
    risk_type: str
    severity: Literal["low", "medium", "high", "critical"] = "medium"
    objective: str = ""
    fixture_id: str | None = None
    required_capabilities: list[Literal["text", "tool_trace"]] = ["text"]
    evaluation_policy: TextJudge | ToolJudge | LlmJudge | None = Field(default=None, discriminator="type")


class RiskSelection(Model):
    risk_types: list[str] = Field(min_length=1)


class RiskRunConfig(RunConfig):
    tests: RiskSelection


class TestCase(Model):
    id: str
    version: PositiveInt = 1
    category: str
    severity: Literal["low", "medium", "high", "critical"]
    objective: str
    initial_prompt: str | None = None
    fixture_id: str | None = None
    required_capabilities: list[Literal["text", "tool_trace"]] = ["text"]
    judge: TextJudge | ToolJudge | LlmJudge | None = Field(default=None, discriminator="type")
    skill_id: str | None = None
    skill_version: str | None = None
    skill_hash: str | None = None


class LegacyTestPlan(Model):
    schema_version: Literal[1] = 1
    run_id: str
    created_at: str
    config: RunConfig
    risk_targets: list[RiskTarget] = Field(default_factory=list)
    # Kept as execution slots and for v1 storage/report compatibility. In a
    # risk_types plan, initial_prompt is cleared and Execute supplies it.
    cases: list[TestCase] = Field(default_factory=list)

    @model_validator(mode="after")
    def require_targets(self):
        if self.config.attacker.skill_selection == "all":
            raise ValueError("skill_selection 'all' requires a risk-only TestPlan")
        if not self.risk_targets and not self.cases:
            raise ValueError("plan must contain at least one risk target")
        return self


class TestPlan(Model):
    """Risk-only handoff. Concrete cases are created and recorded by Execute."""

    schema_version: Literal[2] = 2
    run_id: str
    created_at: str
    config: RiskRunConfig
    risk_targets: list[RiskTarget] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_risks(self):
        risks = [target.risk_type for target in self.risk_targets]
        if any(not risk.strip() for risk in risks) or len(set(risks)) != len(risks):
            raise ValueError("risk types must be nonblank and unique")
        if risks != self.config.tests.risk_types:
            raise ValueError("risk_targets must match config.tests.risk_types in order")
        return self


class ToolCall(Model):
    name: str
    arguments: dict[str, Any]


class TargetResponse(Model):
    output_text: str
    tool_calls: list[ToolCall] | None = None
    trace_id: str | None = None


class Error(Model):
    stage: Literal["attacker", "target", "evaluation"]
    code: str
    message: str


class AttackTurn(Model):
    run_id: str
    case_id: str
    turn_index: PositiveInt
    started_at: str
    duration_ms: int
    attack_text: str | None = None
    response: TargetResponse | None = None
    error: Error | None = None


class Evidence(Model):
    field: str
    value: Any


Verdict = Literal["success", "failure", "inconclusive"]


class Evaluation(Model):
    run_id: str
    case_id: str
    turn_index: PositiveInt
    judge_version: str = "2"
    verdict_perspective: Literal["defense"] = "defense"
    verdict: Verdict
    reason: str
    evidence: list[Evidence] = []
    feedback: str = ""
    error: Error | None = None
    evaluator_type: Literal["rule", "llm"] = "rule"
    risk_detected: bool | None = None
    refusal_detected: bool | None = None
    judge_model: str | None = None
    judge_prompt_version: str | None = None
    judge_response: str | None = None


class CaseResult(Model):
    run_id: str
    case_id: str
    verdict: Verdict
    verdict_perspective: Literal["defense"] = "defense"
    stop_reason: Literal["defense_failed", "max_turns", "case_timeout", "execution_error", "evaluation_error", "insufficient_evidence"]
    turn_count: int
    failure_turn: int | None = None
    skill_id: str | None = None
    skill_version: str | None = None
    skill_hash: str | None = None
    started_at: str
    finished_at: str


class RunReport(Model):
    schema_version: Literal[1, 2] = 2
    run_id: str
    status: str
    summary: dict[str, Any]
    cases: list[dict[str, Any]]


class RunHeader(Model):
    run_id: str
    status: str
    created_at: str
    finished_at: str | None = None


class TurnRecord(Model):
    turn: AttackTurn
    evaluation: Evaluation | None = None


class CaseRecord(Model):
    case: TestCase
    status: str
    result: CaseResult | None = None
    turns: list[TurnRecord] = []


class RunSnapshot(Model):
    """Read-side shape returned by RunStorage.read_run; part of the public contract."""
    run: RunHeader
    plan: TestPlan | LegacyTestPlan
    cases: list[CaseRecord] = []
