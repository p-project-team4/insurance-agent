"""로깅 설정. 앱 시작 경로(api.create_app)에서 한 번만 부른다.

파이썬 루트 로거의 기본 레벨은 WARNING이라, 설정 없이 두면 감사 로그(INFO)가 버려진다.
"""

from __future__ import annotations

import logging
import sys

AUDIT_LOGGER = "query_service.audit"


def configure_logging(level: int = logging.INFO) -> logging.Logger:
    """감사 로거를 INFO로 켜고 표준 출력 핸들러를 한 번만 붙인다 (여러 번 불러도 중복 없음).

    propagate는 그대로 둔다. 운영에서 루트 로거에 파일·수집기 핸들러를 붙이면 그쪽으로도 간다.
    """
    logger = logging.getLogger(AUDIT_LOGGER)
    logger.setLevel(level)
    if not any(getattr(h, "_query_service_audit", False) for h in logger.handlers):
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter("%(message)s"))  # 메시지 자체가 JSON 한 줄
        handler._query_service_audit = True  # type: ignore[attr-defined]
        logger.addHandler(handler)
    return logger
