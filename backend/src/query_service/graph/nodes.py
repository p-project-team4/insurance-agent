"""그래프 노드. 각 노드는 State를 받아 바꿀 필드만 dict로 돌려준다.

흐름:  guard ─BLOCK→ respond
         └→ scope ─ABSTAIN→ respond
              └→ clarify ─CLARIFY→ respond
                   └→ interpret ─CLARIFY/BLOCK/ABSTAIN→ respond
                        └─RESOLVED→ [judge] ─CLARIFY/ABSTAIN→ respond
                                      │  └─RETRY(뜻이 다름)→ retry
                                      └─PASS→ engine ─CLARIFY/BLOCK/ABSTAIN→ respond
                                      │  └─RETRY(실행 전 검사 실패)→ retry
                                      └─EXECUTED→ validate_result ─통과→ respond (ANSWER)
                                                       └─실패→ retry
         retry ─한도 안→ interpret (재해석, 실패 사유를 feedback으로 전달)
           └─한도 초과→ respond (ABSTAIN)

해석은 interpret 노드(QueryInterpreter), 실행 전 검사는 엔진 책임,
결과 검증은 validate_result 노드가 한다.
judge 노드는 Components.judge가 있을 때만 넣는다 (B2).
상태 변환표는 insurance_common/contracts.py 참고.
노드는 ports.py의 Protocol만 부르므로, 모듈을 바꿔도 이 파일은 고치지 않는다.
"""

from __future__ import annotations

import inspect
import time
from collections.abc import Callable
from functools import lru_cache
from typing import Any

from semantic_layer.clarification import (
    ClarificationPrompt,
    PendingClarification,
    explicit_period,
    short_reply,
)
from semantic_layer.grounding import CatalogGrounding
from semantic_layer.intent import IntentConditions
from semantic_layer.service import INSURANCE_CATALOG, load_catalog, redact_target_mentions

from query_service.contracts import InternalStatus, ReasonCode, Status
from query_service.graph.state import GraphState, Turn, new_attempt_state
from query_service.ports import (
    Components,
    Decision,
    EngineResult,
    EngineStatus,
    Interpretation,
    QueryIR,
)

NodeFn = Callable[[GraphState], dict[str, Any]]

# 실패 단계 → 재해석 한도를 넘었을 때의 최종 사유 코드 (docs/status-criteria.md)
STAGE_SEMANTIC = "semantic"
STAGE_PRECHECK = "precheck"
STAGE_JUDGE = "judge"

# 엔진이 행 수 상한에서 결과를 잘랐을 때 근거(applied_rules)에 붙이는 문장
TRUNCATED_RULE = "결과가 행 수 상한을 넘어 앞부분만 표시 (전체 건수 아님)"
PARTIAL_RANGE_RULE = "요청 기간 중 데이터가 있는 구간만 집계"
PARTIAL_SCOPE_KEYS = ("데이터 제공 범위", "실제 반영 기간")
_UNSET_BOUNDS = object()
STAGE_VALIDATION = "validation"
EXHAUSTED_REASON = {
    STAGE_SEMANTIC: ReasonCode.ABSTAIN_SEMANTIC,
    STAGE_PRECHECK: ReasonCode.ABSTAIN_PRECHECK_FAILED,
    STAGE_JUDGE: ReasonCode.ABSTAIN_JUDGE_FAILED,
    STAGE_VALIDATION: ReasonCode.ABSTAIN_RESULT_INVALID,
}
EXHAUSTED_MESSAGE = {
    STAGE_SEMANTIC: "{n}번 해석했지만 조회 조건을 확정할 수 없습니다.",
    STAGE_PRECHECK: "조회문을 {n}번 만들었지만 실행 전 검사를 통과하지 못해 "
    "답을 확정할 수 없습니다.",
    STAGE_JUDGE: "{n}번 해석했지만 질문의 뜻과 맞는 해석인지 확인하지 못해 "
    "답을 확정할 수 없습니다.",
    STAGE_VALIDATION: "{n}번 조회했지만 결과 검증을 통과하지 못해 답을 확정할 수 없습니다.",
}


def _timed(name: str, fn: NodeFn) -> NodeFn:
    """노드 실행 시간과 지나간 순서를 State에 남긴다 (재시도로 다시 지나가면 시간을 더한다)."""

    def wrapper(state: GraphState) -> dict[str, Any]:
        started = time.perf_counter()
        update = fn(state)
        elapsed = round((time.perf_counter() - started) * 1000, 3)
        node_ms = dict(state.get("node_ms", {}))
        node_ms[name] = round(node_ms.get(name, 0.0) + elapsed, 3)
        update["node_trace"] = [*state.get("node_trace", []), name]
        update["node_ms"] = node_ms
        return update

    wrapper.__name__ = name
    return wrapper


def _decision_update(status: Status, decision: Decision) -> dict[str, Any]:
    if not decision.hit:
        return {}
    update: dict[str, Any] = {
        "status": status.value,
        "reason_code": decision.reason_code,
        "message": decision.message,
        "applied_rules": list(decision.applied_rules),
        "clarify_options": list(decision.clarify_options),
    }
    if decision.empty_reason is not None:
        update["empty_reason"] = decision.empty_reason.value
        update["row_count"] = 0
    return update


def _interpretation_update(i: Interpretation) -> dict[str, Any]:
    if i.status is InternalStatus.RETRY:
        return {
            "attempted_ir": i.attempted_ir.model_dump(mode="json") if i.attempted_ir else None,
            "failure": {"stage": STAGE_SEMANTIC, "code": ReasonCode.RETRY_SEMANTIC.value,
                        "message": i.message},
        }
    semantic = i.semantic.model_dump(mode="json") if i.semantic else None
    if i.resolved:
        assert i.query_ir is not None
        return {
            "query_ir": i.query_ir.model_dump(mode="json"),
            "interpret_rules": list(i.applied_rules),
            "semantic": semantic,
            "applied_rules": list(i.applied_rules),
        }
    return {
        "status": Status(i.status).value,
        "semantic": semantic,
        "reason_code": i.reason_code,
        "message": i.message,
        "applied_rules": list(i.applied_rules),
        "clarify_options": list(i.clarify_options),
        # 재해석 중 멈춘 경우 이전 시도의 답·표가 남지 않게 비운다
        "query_ir": None,
        "answer": "",
        "columns": [],
        "rows": [],
        "sql": None,
    }


def _result_update(r: EngineResult) -> dict[str, Any]:
    return {
        "answer": r.answer,
        "columns": r.columns,
        "rows": r.rows,
        "sql": r.sql,
        "query_ir": r.query_ir,
        # 잘렸으면 row_count는 "받아 온 행 수"이지 전체 건수가 아니다 (엔진은 상한+1행만 읽는다)
        "row_count": r.effective_row_count,
        "truncated": r.truncated,
        "empty_reason": r.empty_reason.value if r.empty_reason else None,
        "applied_rules": r.applied_rules,
        "scope": r.scope,
        "validation": list(r.validation),
        "total": r.total,
        "total_column": r.total_column,
    }


def _accepts_kwarg(fn: Callable[..., Any], name: str) -> bool:
    params = inspect.signature(fn).parameters.values()
    return any(p.name == name or p.kind is inspect.Parameter.VAR_KEYWORD for p in params)


def _resolve_ir_data_bounds(
    db_ranges: dict[str, Any], ir: QueryIR
) -> tuple[str, str] | None | object:
    """QueryIR의 지표·기간 기준에 해당하는 권위 있는 DB 범위를 꺼낸다."""
    if ir.period is None:
        return _UNSET_BOUNDS
    by_source = db_ranges.get("by_source") or {}
    date_type = ir.period.date_type
    matched: list[list[str] | None] = []
    for metric in ir.metrics:
        key = f"{metric}:{date_type}"
        if key in by_source:
            matched.append(by_source[key])
    if not matched and date_type in by_source:
        matched.append(by_source[date_type])
    if not matched:
        return _UNSET_BOUNDS
    if any(span is None for span in matched):
        return None
    starts = [span[0] for span in matched if span is not None]
    ends = [span[1] for span in matched if span is not None]
    return (min(starts), max(ends))


def _strip_pre_engine_partial_rules(rules: list[str]) -> list[str]:
    return [
        rule
        for rule in rules
        if rule != PARTIAL_RANGE_RULE and not rule.startswith("데이터 제공 범위:")
    ]


def _engine_partial_range_rule(scope: dict[str, str]) -> str | None:
    avail = scope.get("데이터 제공 범위")
    eff = scope.get("실제 반영 기간")
    if isinstance(avail, str) and isinstance(eff, str) and "~" in avail and "~" in eff:
        avail_dot = avail.replace("-", ".")
        eff_dot = eff.replace("-", ".")
        return f"데이터 제공 범위: {avail_dot} (실제 반영 구간: {eff_dot})"
    return None


@lru_cache(maxsize=1)
def _insurance_grounding() -> CatalogGrounding:
    return CatalogGrounding(load_catalog(INSURANCE_CATALOG))


def make_nodes(
    c: Components, *, enable_result_validation: bool, max_retries: int
) -> dict[str, NodeFn]:
    def current_history(state: GraphState) -> list[Turn]:
        # Only the uninterrupted conversation for this target; old checkpoints lack ownership.
        history = state.get("history", [])
        start = len(history)
        while (
            start
            and "target" in history[start - 1]
            and history[start - 1]["target"] == state.get("target")
        ):
            start -= 1
        return history[start:]

    def pending_for(state: GraphState) -> PendingClarification | None:
        raw = state.get("pending_clarification")
        if raw and raw["target_id"] == state.get("target") and not state.get("fresh_question"):
            return PendingClarification.model_validate(raw)
        return None

    def policy(state, checker, status, *, extra_check_kwargs: dict[str, Any] | None = None):
        question = state["question"]
        history = current_history(state)
        pending = pending_for(state)
        kw = extra_check_kwargs or {}
        decision = checker.check(question, state.get("target"), history, **kw)
        if decision.hit:
            return _decision_update(status, decision)
        if pending is None:
            return {}
        kind, _ = short_reply(question, pending)
        if kind == "cancel":
            return {}
        for text in pending.policy_inputs(question):
            decision = checker.check(text, state.get("target"), history, **kw)
            if decision.hit:
                stop = _decision_update(status, decision)
                # An option or bare fragment cannot be a self-contained new query.
                if kind or len(question.split()) == 1:
                    return stop
                return {"pending_policy_stop": state.get("pending_policy_stop") or stop}
        return {}

    def guard(state: GraphState) -> dict[str, Any]:
        update = policy(state, c.guard, Status.BLOCK)
        target = state.get("target")
        if "context_target" not in state or state["context_target"] != target:
            update.update(
                previous_ir=None,
                previous_origins=None,
                pending_clarification=None,
                context_target=target,
            )
        return update

    def scope(state: GraphState) -> dict[str, Any]:
        extra_kw: dict[str, Any] = {}
        loaded_ranges: list[dict[str, Any]] = []
        if hasattr(c.engine, "get_data_ranges") and _accepts_kwarg(
            c.scope.check, "load_data_bounds"
        ):
            def _load_envelope() -> tuple[str, str] | None:
                if not loaded_ranges:
                    existing = state.get("db_data_ranges")
                    loaded_ranges.append(
                        existing if existing is not None else c.engine.get_data_ranges()
                    )
                env = loaded_ranges[0].get("envelope")
                return (env[0], env[1]) if env else None

            extra_kw["load_data_bounds"] = _load_envelope
        update = policy(state, c.scope, Status.ABSTAIN, extra_check_kwargs=extra_kw)
        if loaded_ranges:
            update["db_data_ranges"] = loaded_ranges[0]
        return update

    def clarify(state: GraphState) -> dict[str, Any]:
        pending = pending_for(state)
        kind, _ = short_reply(state["question"], pending)
        if kind == "cancel" or (kind == "unspecified" and not pending):
            message = (
                "조회 요청을 취소했습니다."
                if kind == "cancel"
                else "확인할 질문이 없습니다. 조회할 내용을 입력해 주세요."
            )
            return {
                "status": Status.ABSTAIN.value,
                "reason_code": ReasonCode.ABSTAIN_SEMANTIC.value,
                "message": message,
            }
        if pending and kind == "unspecified":
            return {
                "status": Status.CLARIFY.value,
                "reason_code": state["history"][-1]["reason_code"],
                "message": pending.prompt.message,
                "clarify_options": pending.prompt.options,
                "requires_input": pending.prompt.requires_input,
            }
        if kind in ("choice", "confirm"):
            return {}
        history = [] if state.get("fresh_question") else current_history(state)
        d = c.clarify.check(state["question"], state.get("target"), history)
        update = _decision_update(Status.CLARIFY, d)
        if d.hit and pending:
            # Preserve the detector stop. Interpretation distinguishes a related
            # clarification from an independent question that also hit a rule.
            return {"detected_clarification": update}
        return update

    def previous_for_turn(state: GraphState) -> QueryIR | None:
        if state.get("pending_clarification") or state.get("fresh_question"):
            return None
        previous = state.get("previous_ir")
        return QueryIR.model_validate(previous) if previous else None

    def accepts_previous_origins(fn: Callable[..., Any]) -> bool:
        params = inspect.signature(fn).parameters.values()
        return any(
            p.name == "previous_origins" or p.kind is inspect.Parameter.VAR_KEYWORD
            for p in params
        )

    def interpret(state: GraphState) -> dict[str, Any]:
        pending = pending_for(state)
        attempted = state.get("attempted_ir")
        context = pending
        history = current_history(state)
        if pending and state.get("pending_policy_stop"):
            # Only the current utterance passed policy. Never send the flagged
            # combination for classification. A continuation gets the held stop.
            context = PendingClarification(
                target_id=pending.target_id,
                original_question="",
                prompt=ClarificationPrompt(message=""),
            )
            history = []
        elif state.get("fresh_question"):
            history = []
        prev_ir = previous_for_turn(state)
        db_ranges = state.get("db_data_ranges")
        if db_ranges is None and hasattr(c.engine, "get_data_ranges"):
            db_ranges = c.engine.get_data_ranges()
        extra_kwargs: dict[str, Any] = {}
        if context:
            extra_kwargs["pending_clarification"] = context
        if (
            prev_ir is not None
            and (prev_origins := state.get("previous_origins"))
            and accepts_previous_origins(c.interpreter.interpret)
        ):
            extra_kwargs["previous_origins"] = prev_origins
        if db_ranges is not None and _accepts_kwarg(c.interpreter.interpret, "data_ranges"):
            env = db_ranges.get("envelope")
            extra_kwargs["data_start_month"] = env[0] if env else None
            if env:
                extra_kwargs["data_reference_month"] = env[1]
            extra_kwargs["data_ranges"] = {
                k: (v[0], v[1]) if v else None
                for k, v in (db_ranges.get("by_source") or {}).items()
            }
        i = c.interpreter.interpret(
            state["question"],
            state.get("target"),
            history,
            prev_ir,
            list(state.get("feedback", [])),
            attempted_ir=QueryIR.model_validate(attempted) if attempted else None,
            **extra_kwargs,
        )
        if pending and i.starts_new_question:
            return {
                "pending_clarification": None,
                "fresh_question": True,
                "detected_clarification": None,
                "pending_policy_stop": None,
                "attempted_ir": None,
                "feedback": [],
                "failure": None,
                "query_ir": None,
            }
        if stop := state.get("pending_policy_stop"):
            return stop
        # 정규화된 실제 기간(QueryIR.period)을 일반·미결 모두 동일 정책으로 검사 (BUG-05).
        period_decision: Decision | None = None
        source_bounds: tuple[str, str] | None | object = _UNSET_BOUNDS
        if i.resolved and not i.starts_new_question and i.query_ir.period:
            if db_ranges is not None and _accepts_kwarg(c.scope.check_period, "data_bounds"):
                source_bounds = _resolve_ir_data_bounds(db_ranges, i.query_ir)
                if source_bounds is not _UNSET_BOUNDS:
                    period_decision = c.scope.check_period(
                        i.query_ir.period, data_bounds=source_bounds
                    )
                else:
                    period_decision = c.scope.check_period(i.query_ir.period)
            else:
                period_decision = c.scope.check_period(i.query_ir.period)
            if period_decision.hit:
                abstain_update = _decision_update(Status.ABSTAIN, period_decision)
                if isinstance(source_bounds, tuple):
                    abstain_update["scope"] = {
                        "데이터 제공 범위": f"{source_bounds[0]}~{source_bounds[1]}"
                    }
                if i.semantic is not None:
                    abstain_update["semantic"] = i.semantic.model_dump()
                if db_ranges is not None:
                    abstain_update["db_data_ranges"] = db_ranges
                return abstain_update
        update = _interpretation_update(i)
        if db_ranges is not None:
            update["db_data_ranges"] = db_ranges
        engine_authoritative = bool(getattr(c.engine, "authoritative_data_range", False))
        if period_decision is not None and not period_decision.hit and not engine_authoritative:
            if period_decision.applied_rules:
                merged_rules = list(
                    dict.fromkeys(
                        [*update.get("interpret_rules", []), *period_decision.applied_rules]
                    )
                )
                update["interpret_rules"] = merged_rules
                update["applied_rules"] = merged_rules
            if period_decision.message:
                scope_info = dict(state.get("scope") or {})
                if isinstance(source_bounds, tuple):
                    ds, de = source_bounds
                elif hasattr(c.scope, "data_start") and hasattr(c.scope, "data_end"):
                    ds = c.scope.data_start.strftime("%Y-%m")
                    de = c.scope.data_end.strftime("%Y-%m")
                else:
                    ds = de = None
                if ds and de:
                    eff_s = max(i.query_ir.period.start, ds)
                    eff_e = min(i.query_ir.period.end, de)
                    scope_info["데이터 제공 범위"] = f"{ds}~{de}"
                    scope_info["실제 반영 기간"] = f"{eff_s}~{eff_e}"
                update["scope"] = scope_info
                update["message"] = period_decision.message
        detected = state.get("detected_clarification")
        if detected and (i.resolved or i.status == Status.CLARIFY):
            update = dict(detected)
        if i.requires_input and not detected:
            update["requires_input"] = True
        if i.pending_conditions is not None:
            update["pending_conditions"] = i.pending_conditions.model_dump(mode="json")
        return update

    def judge(state: GraphState) -> dict[str, Any]:
        """IR이 질문의 뜻과 같은지 SQL을 만들기 전에 판정한다 (#26). 실행 결과는 넘기지 않는다."""
        assert c.judge is not None
        pending = pending_for(state)
        query_ir = QueryIR.model_validate(state["query_ir"])
        target_id = state.get("target") or query_ir.subject
        question = redact_target_mentions(state["question"], target_id)
        extra = {}
        if pending:
            evidence = [
                redact_target_mentions(t, pending.target_id)
                for t in pending.user_evidence(state["question"])
            ]
            extra["confirmed_context"] = evidence
        d = c.judge.check(
            question,
            query_ir,
            previous_for_turn(state),
            **extra,
        )
        # 감사 로그용 기록. Judge가 쓴 이유 문장은 질문을 그대로 옮길 수 있어서 남기지 않는다
        # (감사 로그는 question 필드만 마스킹한다, #52 리뷰). 판정 종류와 오류 종류만 남긴다.
        record = {
            "query_ir": state["query_ir"],  # 판정한 IR (응답에서 비워도 로그에는 남는다)
            "action": d.action,
            "error_types": list(d.error_types),
        }
        update: dict[str, Any] = {"judge": [*state.get("judge", []), record]}
        if d.action == "PASS":
            return update
        if d.action == "RETRY":
            update["failure"] = {
                "stage": STAGE_JUDGE,
                "code": d.failure_code or "JUDGE_RETRY",
                "message": d.message,
            }
            return update
        # CLARIFY / ABSTAIN: 엔진을 부르지 않고 바로 응답한다. interpret가 멈출 때처럼
        # 확정되지 않은 IR은 응답에서 비운다 (판정한 IR은 위 judge 기록으로 로그에 남는다).
        status = Status.CLARIFY if d.action == "CLARIFY" else Status.ABSTAIN
        update.update(
            status=status.value,
            reason_code=d.reason_code,
            message=d.message,
            clarify_options=(
                _insurance_grounding().display_clarify_options(d.clarify_options)
                if status == Status.CLARIFY
                else list(d.clarify_options)
            ),
            query_ir=None,
            answer="",
            columns=[],
            rows=[],
            sql=None,
        )
        if status == Status.CLARIFY and state.get("pending_conditions"):
            # Delegate slot invalidation to Semantic Layer so Backend stays decoupled
            # from internal checkpoint keys (origins, disputed_fields, metric_evidence_start).
            evidence_start = len(pending.exchanges) + 2 if pending else 1
            invalidated = IntentConditions.model_validate(
                state["pending_conditions"]
            ).invalidate(d.error_types, evidence_start=evidence_start)
            update["pending_conditions"] = invalidated.model_dump(mode="json")
        return update

    def engine(state: GraphState) -> dict[str, Any]:
        """Query IR → SQL·실행 전 검사·실행 (엔진 책임). 상태는 EXECUTED가 아닐 때만 정한다."""
        ir = QueryIR.model_validate(state["query_ir"])
        scope = c.target_scope.resolve(state.get("target"))
        if scope is None:
            return {
                "status": Status.BLOCK.value,
                "reason_code": ReasonCode.BLOCK_SCOPE_VIOLATION.value,
                "message": "요청 대상자가 허용된 조회 범위 밖입니다.",
                "answer": "",
                "columns": [],
                "rows": [],
            }
        r = c.engine.run(ir, scope)
        update = _result_update(r)
        update["query_ir"] = state["query_ir"]
        engine_authoritative = bool(getattr(c.engine, "authoritative_data_range", False))
        merged_scope = dict(state.get("scope") or {})
        interpret_rules = list(state.get("interpret_rules", []))
        if engine_authoritative:
            for key in PARTIAL_SCOPE_KEYS:
                merged_scope.pop(key, None)
            interpret_rules = _strip_pre_engine_partial_rules(interpret_rules)
            if r.status is EngineStatus.EXECUTED:
                update["message"] = None
        merged_scope.update(r.scope)
        update["scope"] = merged_scope
        engine_rules = list(r.applied_rules)
        if engine_authoritative and r.status is EngineStatus.EXECUTED:
            if partial_rule := _engine_partial_range_rule(r.scope):
                engine_rules.append(partial_rule)
        merged_rules = list(dict.fromkeys([*interpret_rules, *engine_rules]))
        if r.truncated and TRUNCATED_RULE not in merged_rules:
            merged_rules.append(TRUNCATED_RULE)
        update["applied_rules"] = merged_rules
        update["failure"] = None
        if r.status is EngineStatus.RETRY:
            update["failure"] = {
                "stage": STAGE_PRECHECK,
                "code": r.reason_code or "PRECHECK_FAILED",
                "message": r.message or "",
            }
        elif r.status is not EngineStatus.EXECUTED:  # BLOCK / ABSTAIN / CLARIFY
            # 엔진이 실행 전 검사에서 멈춘 결과는 그대로 따른다. 표·답변은 내보내지 않는다.
            update.update(
                status=r.status.value,
                reason_code=r.reason_code,
                message=r.message,
                answer="",
                columns=[],
                rows=[],
            )
        return update

    def validate_result(state: GraphState) -> dict[str, Any]:
        """실행 결과를 검증한다. 통과하면 ANSWER, 실패하면 failure를 남겨 retry로 보낸다."""
        if not enable_result_validation:
            skipped = {"check": "결과 검증", "result": "꺼짐"}
            return {"status": Status.ANSWER.value, "validation": [*state["validation"], skipped]}
        result = EngineResult(
            answer=state.get("answer", ""),
            columns=state.get("columns", []),
            rows=state.get("rows", []),
            sql=state.get("sql"),
            query_ir=state.get("query_ir"),
            empty_reason=state.get("empty_reason"),
            row_count=state.get("row_count"),
            truncated=state.get("truncated", False),
            total=state.get("total"),
            total_column=state.get("total_column"),
        )
        outcome = c.validator.validate(result, state["question"], state.get("target"))
        update: dict[str, Any] = {"validation": [*state["validation"], *outcome.checks]}
        if outcome.ok:
            update["status"] = Status.ANSWER.value
        else:
            update["failure"] = {
                "stage": STAGE_VALIDATION,
                "code": outcome.failure_code or "RESULT_INVALID",
                "message": outcome.message or "",
            }
        return update

    def retry(state: GraphState) -> dict[str, Any]:
        """실패 사유를 쌓고 재해석 횟수를 센다. 한도를 넘으면 ABSTAIN으로 끝낸다."""
        # 한도 안이면 interpret로 돌아가 retry_reasons(이전 실패 사유)를 feedback으로 넘긴다.
        # 상한은 config.MAX_REINTERPRET_RETRIES=2(처음 포함 3회),
        # 근거: Self-Refine·LitE-SQL 등에서 개선은 첫 1~2회에 집중.
        failure = state["failure"] or {}
        reasons = [*state.get("retry_reasons", []), failure.get("code", "UNKNOWN")]
        count = state.get("retry_count", 0)
        semantic_failure = failure.get("stage") == STAGE_SEMANTIC
        attempted = state.get("attempted_ir" if semantic_failure else "query_ir")
        if count >= max_retries:
            stage = failure.get("stage", STAGE_VALIDATION)
            return {
                "status": Status.ABSTAIN.value,
                "reason_code": EXHAUSTED_REASON[stage].value,
                "message": EXHAUSTED_MESSAGE[stage].format(n=count + 1),
                "retry_reasons": reasons,
                **new_attempt_state(),
                "attempted_ir": None,
                # 응답에는 확정 못 한 IR·SQL을 내보내지 않지만, 왜 실패했는지 나중에 볼 수 있게
                # 마지막 시도는 감사 로그에만 남긴다 (#47). 시맨틱 실패처럼 IR이 없으면 None.
                "last_attempt": {
                    "stage": stage,
                    "query_ir": attempted,
                    "sql": None if semantic_failure else state.get("sql"),
                },
            }
        # 시맨틱 실패와 Judge 재해석 판정은 이유 문장이 재해석에 쓸모 있어서 문장을 넘긴다.
        # 실행 전 검사·결과 검증 실패는 코드만 넘긴다.
        with_message = failure["stage"] in (STAGE_SEMANTIC, STAGE_JUDGE)
        detail = failure["message"] if with_message else failure["code"]
        return {
            **new_attempt_state(),
            "message": None,
            "attempted_ir": attempted,
            "feedback": [*state.get("feedback", []), detail],
            "retry_count": count + 1,
            "retry_reasons": reasons,
            "failure": None,
        }

    def respond(state: GraphState) -> dict[str, Any]:
        """턴을 마무리하고 history에 요약을 붙인다 (다음 질문의 맥락)."""
        turn: Turn = {
            "question": state["question"],
            "target": state.get("target"),
            "status": state["status"],
            "reason_code": state.get("reason_code"),
            "query_ir": state.get("query_ir") if state["status"] == Status.ANSWER else None,
        }
        update: dict[str, Any] = {
            "history": [turn],
            "attempted_ir": None,
            "feedback": [],
            "failure": None,
        }
        update["pending_clarification"] = None
        if state["status"] == Status.CLARIFY:
            update["query_ir"] = None
            if target := state.get("target"):
                prior = pending_for(state)
                prompt = ClarificationPrompt(
                    requires_input=state.get("requires_input", False),
                    message=state.get("message") or "",
                    options=state.get("clarify_options", []),
                )
                fields = state.get("pending_conditions")
                conditions = IntentConditions.model_validate(fields) if fields is not None else None
                if prior:
                    pending = prior.with_reply(state["question"], prompt, conditions)
                else:
                    pending = PendingClarification(
                        target_id=target,
                        original_question=state["question"],
                        prompt=prompt,
                        conditions=conditions
                        or IntentConditions(time_expression=explicit_period(state["question"])),
                    )
                update["pending_clarification"] = pending.model_dump(mode="json")
        # 답한 턴의 IR과 슬롯 출처만 다음 턴 맥락(previous_ir, previous_origins)으로 남긴다.
        # 그 밖의 턴은 이전 값을 유지한다.
        if state["status"] == Status.ANSWER.value and state.get("query_ir"):
            update["previous_ir"] = state["query_ir"]
            pc = state.get("pending_conditions")
            update["previous_origins"] = (
                dict(pc["origins"])
                if isinstance(pc, dict) and isinstance(pc.get("origins"), dict)
                else None
            )
        return update

    nodes: dict[str, NodeFn] = {
        "guard": guard,
        "scope": scope,
        "clarify": clarify,
        "interpret": interpret,
        "engine": engine,
        "validate_result": validate_result,
        "retry": retry,
        "respond": respond,
    }
    if c.judge is not None:
        nodes["judge"] = judge
    return {name: _timed(name, fn) for name, fn in nodes.items()}


def route_after(next_node: str) -> Callable[[GraphState], str]:
    """판단 노드 뒤 분기: 상태가 정해졌으면 respond로, 아니면 다음 노드로."""

    def route(state: GraphState) -> str:
        return "respond" if state.get("status") else next_node

    route.__name__ = f"route_to_{next_node}"
    return route


def route_after_check(next_node: str) -> Callable[[GraphState], str]:
    """engine·validate_result 뒤 분기: 상태가 정해졌으면 respond, 실패면 retry, 아니면 다음 노드."""

    def route(state: GraphState) -> str:
        if state.get("status"):
            return "respond"
        if state.get("failure"):
            return "retry"
        return next_node

    route.__name__ = f"route_check_to_{next_node}"
    return route
