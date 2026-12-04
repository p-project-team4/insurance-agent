import argparse

from .claude import claude_interpreter
from .demo import SAMPLE
from .service import BUNDLED_CATALOG, resolve


def main() -> None:
    parser = argparse.ArgumentParser(
        description="합성 질문 한 건으로 실제 Claude 연결을 확인합니다."
    )
    parser.add_argument("--model", required=True)
    args = parser.parse_args()
    result = resolve(
        SAMPLE,
        claude_interpreter(args.model, mock_data_only=True),
        catalog_dir=BUNDLED_CATALOG,
    )
    print(f"Claude smoke: {result.status}")
    if result.status != "RESOLVED":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
