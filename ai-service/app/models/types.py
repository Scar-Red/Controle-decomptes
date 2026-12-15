from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field, StringConstraints


MAX_LINES = 2000
DecimalValue = Annotated[Decimal, Field(max_digits=18, decimal_places=6)]
NonNegativeDecimal = Annotated[DecimalValue, Field(ge=0)]
Code = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)]
Unit = Annotated[str, StringConstraints(strip_whitespace=True, max_length=50)]
Designation = Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)]
Severity = Literal["ERREUR", "BLOCAGE", "ALERTE", "ECART", "REVUE"]
Status = Literal["CONFORME", "ERREUR", "BLOCAGE", "ALERTE", "ECART", "REVUE"]
Rule = Literal["RM-01", "RM-02", "RM-03", "RM-04", "RM-05", "RM-06", "RM-07", "RM-08", "RM-09"]
PageNumber = Annotated[int, Field(ge=1, le=50)]
