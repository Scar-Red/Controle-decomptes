from pydantic import BaseModel, ConfigDict, Field

from ..models.statement import Anomaly, ContractLine, Line, PreviousStatement, StatementTotal
from ..models.types import MAX_LINES, Status


class CheckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lines: list[Line] = Field(min_length=1, max_length=MAX_LINES)
    contract: list[ContractLine] = Field(max_length=10000)
    previous_statement: PreviousStatement | None = None
    totals: list[StatementTotal] | None = Field(default=None, max_length=51)


class CheckResult(BaseModel):
    anomalies: list[Anomaly]
    status: Status
