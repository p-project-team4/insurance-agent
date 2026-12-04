"""Semantic Layer와 Compiler가 공유하는 월 단위 조회 계약."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Month = Annotated[str, Field(pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$")]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Period(Model):
    start: Month
    end: Month
    date_type: Literal["accident_month", "payment_month", "contract_start_month"]

    @model_validator(mode="after")
    def check_range(self):
        if self.start > self.end:
            raise ValueError("기간의 시작월이 종료월보다 늦습니다.")
        return self


class QueryIR(Model):
    subject: str
    role: Literal["insured", "victim"] | None = None
    metrics: list[str] = Field(default_factory=list)
    dimensions: list[str] = Field(default_factory=list)
    period: Period | None = None
    group_by: list[str] = Field(default_factory=list)
