"""권한 범위. 컴파일러가 WHERE 조건으로 강제한다."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, field_validator


class Scope(BaseModel):
    """조회해도 되는 대상(가명 차주번호). MVP는 하나로 고정(D12)이지만 구조는 목록이다."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    allowed_join_sns: frozenset[int]

    @field_validator("allowed_join_sns")
    @classmethod
    def _not_empty(cls, value: frozenset[int]) -> frozenset[int]:
        if not value:
            raise ValueError("허용 대상이 비어 있으면 안 됩니다.")
        return value
