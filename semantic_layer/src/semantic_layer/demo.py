from .intent import InterpretedIntent
from .models import SemanticRequest
from .service import BUNDLED_CATALOG, resolve

SAMPLE = SemanticRequest(
    question="합성 사고 건수는?", target_id="demo-A", data_reference_month="2025-01"
)


def mock_interpreter(prompt: str, request_json: str) -> InterpretedIntent:
    """합성 데모용 고정 해석."""
    return InterpretedIntent(
        status="RESOLVED", metrics=["demo_count"], applied_rules=["demo_scope"]
    )


if __name__ == "__main__":
    print(
        resolve(SAMPLE, mock_interpreter, catalog_dir=BUNDLED_CATALOG).model_dump_json(
            indent=2
        )
    )
