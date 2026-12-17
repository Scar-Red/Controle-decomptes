from pydantic import BaseModel, ConfigDict, Field

from ..models.statement import Anomaly, ContractLine, Line, PreviousStatement, StatementTotal
from ..models.types import MAX_LINES, Status


class CheckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lines: list[Line] = Field(min_length=1, max_length=MAX_LINES, description="Lignes du décompte courant.")
    contract: list[ContractLine] = Field(max_length=10000, description="Codes, quantités et prix du bordereau.")
    previous_statement: PreviousStatement | None = None
    totals: list[StatementTotal] | None = Field(default=None, max_length=51)


class CheckResult(BaseModel):
    anomalies: list[Anomaly]
    status: Status


CHECK_EXAMPLES = {
    "decompte-conforme": {
        "summary": "Décompte conforme avec référence précédente",
        "value": {
            "lines": [{
                "code": "A1", "designation": "Béton", "unit": "m3", "quantity": "10.00",
                "previous_quantity": "0.00", "month_quantity": "10.00", "cumulative_quantity": "10.00",
                "unit_price": "100.00", "amount": "1000.00", "page": 1,
            }],
            "contract": [{"code": "A1", "unit": "m3", "unit_price": "100.00", "quantity": "10.00"}],
            "previous_statement": {
                "source": "decompte-01", "lines": [{"code": "A1", "cumulative_quantity": "0.00"}],
            },
            "totals": [{"page": 1, "amount_ht": "1000.00"}],
        },
    },
}
