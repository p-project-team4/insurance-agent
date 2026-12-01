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


class SemanticRequest(Model):
    question: str = Field(min_length=1)
    target_id: str = Field(min_length=1)
    data_reference_month: Month
    previous_ir: QueryIR | None = None


class SemanticResult(Model):
    status: Literal["RESOLVED", "CLARIFY", "BLOCK", "ABSTAIN"]
    query_ir: QueryIR | None = None
    applied_rules: list[str] = Field(default_factory=list)
    clarification: str | None = None
    reason: str | None = None

    @model_validator(mode="after")
    def check_status(self):
        if (self.status == "RESOLVED") != (self.query_ir is not None):
            raise ValueError("RESOLVED에만 Query IR이 필요합니다.")
        if self.status == "CLARIFY" and not (self.clarification or "").strip():
            raise ValueError("CLARIFY에는 재질문이 필요합니다.")
        if self.status in ("BLOCK", "ABSTAIN") and not (self.reason or "").strip():
            raise ValueError("BLOCK과 ABSTAIN에는 이유가 필요합니다.")
        return self
