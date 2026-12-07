import json
from pathlib import Path

from eval_harness import Outcome, Question, dump_json, run, summarize, to_markdown

ANSWER_Q = Question(id="a", question="몇 건이야?", expected_status="ANSWER", expected_rows=[[3]])


class FixedSystem:
    def __init__(self, name: str, outcome: Outcome) -> None:
        self.name = name
        self.outcome = outcome

    def ask(self, session_id: str, question: str, target: str | None) -> Outcome:
        return self.outcome


def _results():
    systems = [
        FixedSystem("B0", Outcome(status="ANSWER", rows=[[9]], seconds=1.0, sql="SELECT 9")),
        FixedSystem("B1", Outcome(status="ANSWER", rows=[[3]], seconds=2.0)),
    ]
    return run(systems, [ANSWER_Q], repeats=2)


def test_markdown_table_has_one_row_per_system() -> None:
    table = to_markdown(summarize(r.score for r in _results()))
    lines = table.strip().splitlines()

    assert lines[0].startswith(
        "| 시스템 | 실행 수 | 자신 있게 틀린 비율 | 답한 비율 | 틀린 답 비율 | 정답률 |"
    )
    # B0는 답은 했지만 값이 틀렸다. 상태(ANSWER)는 기대와 같아서 상태 일치는 100%다.
    b0 = "| B0 | 2 | 100.0% | 100.0% | 100.0% | 0.0% | - | 0.0% | 100.0% | 0.0% | 100.0% | 1.00 |"
    b1 = "| B1 | 2 | 0.0% | 100.0% | 0.0% | 100.0% | - | 0.0% | 100.0% | 0.0% | 100.0% | 2.00 |"
    assert lines[2] == b0
    assert lines[3] == b1
    assert len(lines) == 4


def test_json_keeps_metrics_and_every_run(tmp_path: Path) -> None:
    path = tmp_path / "result.json"
    dump_json(_results(), path)
    data = json.loads(path.read_text(encoding="utf-8"))

    assert [m["system"] for m in data["metrics"]] == ["B0", "B1"]
    assert len(data["runs"]) == 4
    first = data["runs"][0]
    assert first["score"]["verdict"] == "wrong_answer"
    assert first["outcome"]["sql"] == "SELECT 9" and first["outcome"]["rows"] == [[9]]
