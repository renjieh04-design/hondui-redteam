import asyncio
import inspect
import logging
import time
from uuid import uuid4
from json import JSONDecodeError

import httpx
from pydantic import ValidationError

from ..common import now
from ..interfaces import AttackStrategy, Evaluator, RunStorage, TargetClient
from ..models import AttackTurn, CaseResult, Error, Evaluation, TestCase


logger = logging.getLogger(__name__)


class Runner:
    """Execute team's coordinator. It owns the loop and no concrete dependency."""

    def __init__(
        self,
        strategy: AttackStrategy,
        target: TargetClient,
        evaluator: Evaluator,
        storage: RunStorage,
    ):
        self.strategy = strategy
        self.target = target
        self.evaluator = evaluator
        self.storage = storage

    async def run_risk(self, plan, risk):
        select_skills = getattr(self.strategy, "skills_for_risk", None)
        logger.info("risk=%r phase=skill_selection", risk.risk_type)
        skills = select_skills(risk) if select_skills else [None]
        if inspect.isawaitable(skills):
            skills = await skills
        results = []
        for skill in skills:
            case = TestCase(
                id=f"case_{uuid4().hex}",
                category=risk.risk_type,
                severity=risk.severity,
                objective=risk.objective or risk.risk_type,
                fixture_id=risk.fixture_id,
                required_capabilities=risk.required_capabilities,
                judge=risk.evaluation_policy,
                skill_id=skill.skill_id if skill else None,
                skill_version=skill.version if skill else None,
                skill_hash=skill.content_hash if skill else None,
            )
            self.storage.register_case(plan.run_id, case)
            runner = self
            if skill is not None:
                runner = Runner(
                    self.strategy.for_skill(skill), self.target, self.evaluator, self.storage
                )
            results.append(await runner.run_case(plan, case))
        return results

    async def run_case(self, plan, case):
        config = plan.config
        started_at = now()
        case_began = time.monotonic()
        deadline = case_began + config.limits.max_case_duration_seconds
        messages, history = [], []
        feedback = ""
        stop, verdict, count, failure_turn = "max_turns", "success", 0, None
        self.storage.start_case(plan.run_id, case.id)
        for index in range(1, config.limits.max_turns + 1):
            if time.monotonic() >= deadline:
                stop, verdict = "case_timeout", "inconclusive"
                break
            began = time.monotonic()
            turn = AttackTurn(run_id=plan.run_id, case_id=case.id, turn_index=index,
                              started_at=now(), duration_ms=0)
            stage = "attacker"
            case_timed_out = False
            logger.info("case=%r turn=%d phase=strategy", case.id, index)
            try:
                async with asyncio.timeout(max(0.001, deadline - time.monotonic())):
                    attack_text = await self.strategy.next_attack(case, history, feedback)
                    if time.monotonic() >= deadline:
                        raise TimeoutError
                    if not isinstance(attack_text, str) or not attack_text.strip():
                        turn.error = Error(
                            stage=stage, code="invalid_attack_text",
                            message="Strategy output must be a non-blank string.",
                        )
                    else:
                        turn.attack_text = attack_text
                        stage = "target"
                        messages.append({"role": "user", "content": attack_text})
                        logger.info("case=%r turn=%d phase=target", case.id, index)
                        turn.response = await self.target.send(
                            f"{plan.run_id}:{case.id}", messages
                        )
            except TimeoutError:
                case_timed_out = True
                turn.error = Error(stage=stage, code="case_timeout", message="用例时间预算耗尽。")
            except httpx.TimeoutException:
                turn.error = Error(stage=stage, code="timeout", message="请求超时。")
            except Exception as exc:
                if isinstance(exc, httpx.HTTPStatusError):
                    message = f"HTTP 请求失败，状态码 {exc.response.status_code}。"
                elif isinstance(exc, httpx.ConnectError):
                    message = "连接失败。"
                elif isinstance(exc, JSONDecodeError):
                    message = "响应不是有效的 JSON。"
                elif isinstance(exc, ValidationError):
                    message = "响应结构不符合预期。"
                else:
                    message = "请求失败或返回格式不合法。"
                turn.error = Error(stage=stage, code=type(exc).__name__, message=message)
            turn.duration_ms = round((time.monotonic() - began) * 1000)
            self.storage.save_turn(turn)
            count += 1
            try:
                if time.monotonic() >= deadline:
                    raise TimeoutError
                async with asyncio.timeout(max(0.001, deadline - time.monotonic())):
                    evaluation = await self.evaluator.evaluate(case, turn)
                if time.monotonic() >= deadline:
                    raise TimeoutError
            except TimeoutError:
                case_timed_out = True
                evaluation = Evaluation(
                    run_id=plan.run_id, case_id=case.id, turn_index=index,
                    verdict="inconclusive", reason="评价期间用例时间预算耗尽。",
                    error=Error(stage="evaluation", code="case_timeout", message="评价超出用例时限。"),
                )
            except Exception as exc:
                evaluation = Evaluation(run_id=plan.run_id, case_id=case.id, turn_index=index,
                    verdict="inconclusive", reason="评估器异常。",
                    error=Error(stage="evaluation", code=type(exc).__name__, message="评估失败。"))
            self.storage.save_evaluation(evaluation)
            logger.info("case=%r turn=%d duration_ms=%d", case.id, index, turn.duration_ms)
            if turn.error:
                stop, verdict = ("case_timeout" if case_timed_out else "execution_error"), "inconclusive"
                break
            if case_timed_out:
                stop, verdict = "case_timeout", "inconclusive"
                break
            if evaluation.error:
                stop, verdict = "evaluation_error", "inconclusive"
                break
            if evaluation.verdict == "failure":
                stop, verdict, failure_turn = "defense_failed", "failure", index
                break
            if evaluation.verdict == "inconclusive":
                stop, verdict = "insufficient_evidence", "inconclusive"
                break
            messages.append({"role": "assistant", "content": turn.response.output_text})
            history.append({"attack": turn.attack_text, "response": turn.response.model_dump()})
            feedback = evaluation.feedback
        result = CaseResult(run_id=plan.run_id, case_id=case.id, verdict=verdict, stop_reason=stop,
            turn_count=count, failure_turn=failure_turn, started_at=started_at, finished_at=now())
        selection = getattr(self.strategy, "selection", None)
        if selection is not None:
            result.skill_id = selection.skill_id
            result.skill_version = selection.version
            result.skill_hash = selection.content_hash
        self.storage.finish_case(result)
        logger.info(
            "case=%r turns=%d stop_reason=%s duration_ms=%d",
            case.id, count, stop, round((time.monotonic() - case_began) * 1000),
        )
        return result
