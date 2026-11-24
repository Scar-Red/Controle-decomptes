from collections import Counter, defaultdict
from decimal import Decimal, localcontext
from unicodedata import normalize

from .schemas import Anomaly, CheckRequest, CheckResult, HistoryLine, Rule, Severity


CRITICAL_FIELDS = (
    "code", "unit", "quantity", "previous_quantity", "month_quantity",
    "cumulative_quantity", "unit_price", "amount",
)
STATUS_ORDER: tuple[Severity, ...] = ("BLOCAGE", "REVUE", "ERREUR", "ECART", "ALERTE")


def normalize_code(value: str | None) -> str:
    return normalize("NFC", value.strip().upper()) if value else ""


def decimal_text(value: Decimal) -> str:
    return format(value, "f")


def check(request: CheckRequest) -> CheckResult:
    references = {normalize_code(line.code): line for line in request.contract}
    if "" in references or len(references) != len(request.contract):
        raise ValueError("Le bordereau contient un code vide ou dupliqué.")

    history: defaultdict[str, list[HistoryLine]] = defaultdict(list)
    for item in request.history:
        code = normalize_code(item.code)
        if not code:
            raise ValueError("L’historique contient un code vide.")
        history[code].append(item)

    counts = Counter(normalize_code(line.code) for line in request.lines)
    anomalies: list[Anomaly] = []

    with localcontext() as context:
        # Two Decimal(18,6) values can yield a product beyond the default precision.
        context.prec = 60
        for position, line in enumerate(request.lines, start=1):
            code = normalize_code(line.code)
            reference = references.get(code)
            evidence = {"line": position}

            missing = [field for field in CRITICAL_FIELDS if getattr(line, field) in (None, "")]
            if missing:
                anomalies.append(Anomaly(
                    code=line.code, rule="RM-07", severity="REVUE",
                    message="Champs critiques à confirmer.",
                    evidence={**evidence, "fields": missing},
                ))

            if code and not reference:
                anomalies.append(Anomaly(
                    code=line.code, rule="RM-01", severity="ERREUR", observed=line.code,
                    message="Code inexistant dans le bordereau de prix du marché.",
                    evidence=evidence,
                ))

            if code and counts[code] > 1:
                anomalies.append(Anomaly(
                    code=line.code, rule="RM-02", severity="BLOCAGE",
                    observed=str(counts[code]), expected="1", message="Code répété dans le décompte.",
                    evidence=evidence,
                ))

            if reference:
                compare(
                    anomalies, line.code, "RM-03", "BLOCAGE", line.unit_price, reference.unit_price,
                    "Le prix unitaire HT déclaré diffère du prix négocié.", evidence,
                )

            if code and line.previous_quantity is not None:
                entries = history.get(code, [])
                expected_previous = sum((item.quantity for item in entries), Decimal(0))
                if line.previous_quantity != expected_previous:
                    compare(
                        anomalies, line.code, "RM-04", "ALERTE", line.previous_quantity,
                        expected_previous, "La quantité précédente diffère de la somme historique.",
                        {
                            **evidence,
                            "difference": decimal_text(line.previous_quantity - expected_previous),
                            "history": [
                                {"source": item.source, "quantity": decimal_text(item.quantity)}
                                for item in entries
                            ],
                        },
                    )

            if line.previous_quantity is not None and line.month_quantity is not None:
                compare(
                    anomalies, line.code, "RM-05", "ECART", line.cumulative_quantity,
                    line.previous_quantity + line.month_quantity,
                    "La quantité cumulée diffère de la quantité précédente affichée plus la quantité du mois.",
                    evidence,
                )

            if line.cumulative_quantity is not None and line.unit_price is not None:
                compare(
                    anomalies, line.code, "RM-06", "ECART", line.amount,
                    line.cumulative_quantity * line.unit_price,
                    "Le montant HT diffère de la quantité cumulée multipliée par le prix déclaré.",
                    evidence,
                )

    present = {anomaly.severity for anomaly in anomalies}
    status = next((severity for severity in STATUS_ORDER if severity in present), "CONFORME")
    return CheckResult(anomalies=anomalies, status=status)


def compare(
    anomalies: list[Anomaly],
    code: str | None,
    rule: Rule,
    severity: Severity,
    observed: Decimal | None,
    expected: Decimal,
    message: str,
    evidence: dict,
) -> None:
    if observed is not None and observed != expected:
        anomalies.append(Anomaly(
            code=code, rule=rule, severity=severity,
            observed=decimal_text(observed), expected=decimal_text(expected),
            message=message, evidence=evidence,
        ))
