"""StateGraph 조립."""

from __future__ import annotations

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from query_service import config
from query_service.graph.nodes import make_nodes, route_after, route_after_check
from query_service.graph.state import GraphState
from query_service.ports import Components


def build_graph(
    components: Components,
    checkpointer=None,
    *,
    enable_result_validation: bool | None = None,
    max_retries: int | None = None,
):
    """4상태 분기 + 질의 해석 + 결과 검증·재해석 그래프를 만든다.

    checkpointer는 session_id(thread_id)별 State를 저장한다. 기본값은 메모리 저장이라
    서버를 재시작하면 대화 맥락이 사라진다. 운영에서는 SqliteSaver/PostgresSaver로 바꾼다.

    enable_result_validation, max_retries를 주지 않으면 config.py 값을 쓴다
    (ENABLE_RESULT_VALIDATION, MAX_REINTERPRET_RETRIES).
    """
    if enable_result_validation is None:
        enable_result_validation = config.ENABLE_RESULT_VALIDATION
    if max_retries is None:
        max_retries = config.MAX_REINTERPRET_RETRIES
    if max_retries < 0:
        raise ValueError("max_retries는 0 이상이어야 합니다.")

    nodes = make_nodes(
        components, enable_result_validation=enable_result_validation, max_retries=max_retries
    )
    g = StateGraph(GraphState)
    for name, fn in nodes.items():
        g.add_node(name, fn)

    g.add_edge(START, "guard")
    g.add_conditional_edges("guard", route_after("scope"), ["respond", "scope"])
    g.add_conditional_edges("scope", route_after("clarify"), ["respond", "clarify"])
    g.add_conditional_edges("clarify", route_after("interpret"), ["respond", "interpret"])
    # Judge(B2)가 켜져 있으면 interpret → judge → engine, 꺼져 있으면(B1) interpret → engine.
    after_interpret = "judge" if "judge" in nodes else "engine"

    def after_interpretation(state: GraphState) -> str:
        if state.get("fresh_question") and not any(
            state.get(k) for k in ("query_ir", "status", "failure")
        ):
            return "interpret"
        return route_after_check(after_interpret)(state)

    g.add_conditional_edges(
        "interpret", after_interpretation, ["interpret", "respond", "retry", after_interpret]
    )
    if "judge" in nodes:
        g.add_conditional_edges(
            "judge", route_after_check("engine"), ["respond", "retry", "engine"]
        )
    g.add_conditional_edges(
        "engine", route_after_check("validate_result"), ["respond", "retry", "validate_result"]
    )
    g.add_conditional_edges("validate_result", route_after_check("respond"), ["respond", "retry"])
    # 재해석: retry는 interpret로 돌아가 이전 실패 사유(feedback)와 previous_ir를 함께 넘긴다.
    #   상한은 config.MAX_REINTERPRET_RETRIES=2(처음 포함 3회),
    #   근거: Self-Refine·LitE-SQL 등에서 개선은 첫 1~2회에 집중.
    g.add_conditional_edges("retry", route_after("interpret"), ["respond", "interpret"])
    g.add_edge("respond", END)

    return g.compile(checkpointer=checkpointer if checkpointer is not None else InMemorySaver())
