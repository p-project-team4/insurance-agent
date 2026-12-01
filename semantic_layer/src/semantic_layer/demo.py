from .models import QueryIR, SemanticRequest, SemanticResult
from .service import resolve

SAMPLE = SemanticRequest(
    question="합성 사고 건수는?", target_id="demo-A", data_reference_month="2025-01"
)


def mock_interpreter(prompt: str, request_json: str) -> SemanticResult:
    """호출 경로 확인을 위한 고정 응답. 자연어 해석 성능을 측정하지 않는다."""
    request = SemanticRequest.model_validate_json(request_json)
    return SemanticResult(
        status="RESOLVED",
        query_ir=QueryIR(subject=request.target_id, metrics=["demo_count"]),
        applied_rules=["demo_scope"],
    )


if __name__ == "__main__":
    print(resolve(SAMPLE, mock_interpreter).model_dump_json(indent=2))
