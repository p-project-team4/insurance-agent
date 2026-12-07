"""결과 표(마크다운)와 원자료(JSON) 출력."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

from eval_harness.metrics import Metrics, summarize
from eval_harness.runner import RunResult

_COLUMNS = (
    ("자신 있게 틀린 비율", "confident_wrong_rate"),
    ("답한 비율", "answered_rate"),
    ("틀린 답 비율", "wrong_answer_rate"),
    ("정답률", "answer_accuracy"),
    ("거절 정확도", "refusal_accuracy"),
    ("불필요한 거절", "unneeded_refusal_rate"),
    ("상태 일치", "status_match_rate"),
    ("오류", "error_rate"),
    ("반복 일치율", "consistency"),
)


def _percent(value: float | None) -> str:
    return "-" if value is None else f"{value * 100:.1f}%"


def to_markdown(metrics: Sequence[Metrics]) -> str:
    """시스템별 지표를 마크다운 표로 만든다. 계산할 수 없는 값은 '-'로 적는다."""
    header = ["시스템", "실행 수", *(title for title, _ in _COLUMNS), "평균 시간(초)"]
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    for m in metrics:
        seconds = "-" if m.mean_seconds is None else f"{m.mean_seconds:.2f}"
        rates = [_percent(getattr(m, key)) for _, key in _COLUMNS]
        cells = [m.system, str(m.runs), *rates, seconds]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def dump_json(results: Sequence[RunResult], path: str | Path) -> None:
    """실행별 원자료와 시스템별 지표를 JSON 파일 하나로 남긴다."""
    payload = {
        "metrics": [m.model_dump(mode="json") for m in summarize(r.score for r in results)],
        "runs": [r.model_dump(mode="json") for r in results],
    }
    Path(path).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8"
    )
