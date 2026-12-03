"""Query IR 사본.

semantic_layer/models.py의 DRAFT를 따른 사본, 합의 전. 필드와 검증을 바꾸지 않는다.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Month = Annotated[str, Field(pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$")]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Period(_Model):
    """기간. start·end는 'YYYY-MM', date_type은 기간을 거는 기준 날짜."""

    start: Month
    end: Month
    date_type: Literal["accident_month", "payment_month", "contract_start_month"]

    @model_validator(mode="after")
    def check_range(self):
        if self.start > self.end:
            raise ValueError("기간의 시작월이 종료월보다 늦습니다.")
        return self


class QueryIR(_Model):
    """질의 해석 결과. semantic_layer/models.py의 DRAFT를 따른 사본, 합의 전."""

    subject: str
    role: Literal["insured", "victim"] | None = None
    metrics: list[str] = Field(default_factory=list)
    dimensions: list[str] = Field(default_factory=list)
    period: Period | None = None
    group_by: list[str] = Field(default_factory=list)
