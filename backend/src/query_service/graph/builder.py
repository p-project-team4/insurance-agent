"""StateGraph 조립."""

from __future__ import annotations

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from query_service.graph.nodes import make_nodes, route_after
from query_service.graph.state import GraphState
from query_service.ports import Components


def build_graph(components: Components, checkpointer=None):
    """4상태 분기 그래프를 만든다.

    checkpointer는 session_id(thread_id)별 State를 저장한다. 기본값은 메모리 저장이라
    서버를 재시작하면 대화 맥락이 사라진다. 운영에서는 SqliteSaver/PostgresSaver로 바꾼다.
    """
    nodes = make_nodes(components)
    g = StateGraph(GraphState)
    for name, fn in nodes.items():
        g.add_node(name, fn)

    g.add_edge(START, "guard")
    g.add_conditional_edges("guard", route_after("scope"), ["respond", "scope"])
    g.add_conditional_edges("scope", route_after("clarify"), ["respond", "clarify"])
    g.add_conditional_edges("clarify", route_after("engine"), ["respond", "engine"])
    g.add_edge("engine", "respond")
    g.add_edge("respond", END)

    return g.compile(checkpointer=checkpointer if checkpointer is not None else InMemorySaver())
