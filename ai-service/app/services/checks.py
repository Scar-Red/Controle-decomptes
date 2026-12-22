import re
from collections import Counter, defaultdict
from decimal import Decimal, localcontext
from unicodedata import normalize

from ..models.statement import Anomaly, Line, StatementTotal
from ..models.types import Rule, Severity
from ..schemas.controls import CheckRequest, CheckResult


CRITICAL_FIELDS = (
    "code", "unit", "quantity", "previous_quantity", "month_quantity",
    "cumulative_quantity", "unit_price", "amount",
)
STATUS_ORDER: tuple[Severity, ...] = ("BLOCAGE", "REVUE", "ERREUR", "ECART", "ALERTE")
HT_TOLERANCE = Decimal("100")


def normalize_code(value: str | None) -> str:
    # Les scans produisent souvent « E1 – 1 » pour « E1-1 ». Conserver les
    # autres espaces et la ponctuation qui peuvent distinguer deux prestations.
    code = normalize("NFC", value.strip().upper()) if value else ""
    return re.sub(r"\s*[-‐‑‒–—−]\s*", "-", code)


def decimal_text(value: Decimal) -> str:
    return format(value, "f")


def check(request: CheckRequest) -> CheckResult:
    references = {normalize_code(line.code): line for line in request.contract}
    if "" in references or len(references) != len(request.contract):
        raise ValueError("Le bordereau contient un code vide ou dupliqué.")

    previous = request.previous_statement
    previous_totals: defaultdict[str, list[Decimal | None]] = defaultdict(list)
    by_price: defaultdict[tuple[str, Decimal], list[Decimal | None]] = defaultdict(list)
    if previous:
        for item in previous.lines:
            code = normalize_code(item.code)
            if not code:
                raise ValueError("Le décompte précédent contient un code vide.")
            previous_totals[code].append(item.cumulative_quantity)
            if item.unit_price is not None:
                by_price[code, item.unit_price].append(item.cumulative_quantity)

    counts = Counter(normalize_code(line.code) for line in request.lines)
    price_counts = Counter((normalize_code(line.code), line.unit_price) for line in request.lines)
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
                if reference.quantity is None:
                    anomalies.append(Anomaly(
                        code=line.code, rule="RM-09", severity="ALERTE", evidence=evidence,
                        message="Quantité de référence indisponible dans le bordereau associé.",
                    ))
                else:
                    compare(
                        anomalies, line.code, "RM-09", "BLOCAGE", line.quantity, reference.quantity,
                        "La quantité du marché déclarée diffère de celle du bordereau.", evidence,
                    )

            if code and line.previous_quantity is not None:
                totals = previous_totals.get(code, [])
                # Pour un code répété, ne jamais choisir le cumul d'après la
                # quantité à contrôler ou l'ordre des lignes.
                candidates = totals
                if len(totals) > 1:
                    candidates = []
                    if line.unit_price is not None and price_counts[code, line.unit_price] == 1:
                        candidates = by_price.get((code, line.unit_price), [])
                # Seul le début de l'historique implique un cumul nul.
                expected_previous = Decimal(0) if previous is None else (
                    candidates[0] if len(candidates) == 1 else None
                )
                new_item = previous is not None and bool(previous.lines) and not totals and line.previous_quantity == 0
                if not new_item and line.previous_quantity != expected_previous:
                    previous_evidence = None
                    if previous:
                        previous_evidence = {
                            "source": previous.source,
                            "code_present": bool(totals),
                            "cumulative_quantity": (
                                decimal_text(expected_previous) if totals and expected_previous is not None else None
                            ),
                        }
                        if len(totals) > 1 and len(candidates) == 1:
                            previous_evidence["unit_price"] = decimal_text(line.unit_price)
                    message = "La quantité précédente diffère du cumul attendu."
                    difference = None
                    if previous is not None and not totals:
                        message = "Code absent du décompte précédent. Vérifiez le report sur le document original."
                    elif expected_previous is None:
                        message = "Le cumul de ce code dans le décompte précédent est absent ou ambigu."
                    else:
                        difference = decimal_text(line.previous_quantity - expected_previous)
                    anomalies.append(Anomaly(
                        code=line.code, rule="RM-04", severity="ALERTE",
                        observed=decimal_text(line.previous_quantity),
                        expected=decimal_text(expected_previous) if expected_previous is not None else None,
                        message=message,
                        evidence={**evidence, "previous_statement": previous_evidence, "difference": difference},
                    ))

            if (
                line.previous_quantity is not None and line.month_quantity is not None
                and line.previous_quantity != line.month_quantity
            ):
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
                    "L’écart entre le montant HT et le produit quantité cumulée × prix unitaire dépasse 100 DH.",
                    evidence, tolerance=HT_TOLERANCE,
                )

        if request.totals is not None:
            check_totals(anomalies, request.lines, request.totals)

    present = {anomaly.severity for anomaly in anomalies}
    status = next((severity for severity in STATUS_ORDER if severity in present), "CONFORME")
    return CheckResult(anomalies=anomalies, status=status)


def check_totals(anomalies: list[Anomaly], lines: list[Line], totals: list[StatementTotal]) -> None:
    declarations: defaultdict[int | None, list[Decimal | None]] = defaultdict(list)
    for total in totals:
        declarations[total.page].append(total.amount_ht)
    by_page: defaultdict[int | None, list[Line]] = defaultdict(list)
    for line in lines:
        by_page[line.page].append(line)
    if None in by_page or not by_page.keys() <= declarations.keys():
        declarations.setdefault(None, [])

    for page, amounts in declarations.items():
        scope = "du décompte" if page is None else f"de la page {page}"
        evidence = {"page": page} if page is not None else {}
        if len(amounts) != 1 or amounts[0] is None:
            anomalies.append(Anomaly(
                rule="RM-08", severity="REVUE", evidence=evidence,
                message=f"Confirmez le total HT {scope} figurant sur l’original.",
            ))
            continue
        relevant = lines if page is None else by_page[page]
        if not relevant or (page is not None and by_page.get(None)):
            anomalies.append(Anomaly(
                rule="RM-08", severity="REVUE", evidence=evidence,
                message=f"Confirmez l’affectation des lignes aux pages pour vérifier le total HT {scope}.",
            ))
            continue
        if any(line.amount is None for line in relevant):
            continue
        expected = sum((line.amount for line in relevant if line.amount is not None), Decimal(0))
        compare(
            anomalies, None, "RM-08", "ECART", amounts[0], expected,
            f"L’écart entre le total HT {scope} et la somme des lignes dépasse 100 DH.",
            evidence, tolerance=HT_TOLERANCE,
        )


def compare(
    anomalies: list[Anomaly],
    code: str | None,
    rule: Rule,
    severity: Severity,
    observed: Decimal | None,
    expected: Decimal,
    message: str,
    evidence: dict,
    *,
    tolerance: Decimal = Decimal(0),
) -> None:
    if observed is not None and abs(observed - expected) > tolerance:
        if tolerance:
            evidence = {**evidence, "difference": decimal_text(observed - expected), "tolerance": decimal_text(tolerance)}
        anomalies.append(Anomaly(
            code=code, rule=rule, severity=severity,
            observed=decimal_text(observed), expected=decimal_text(expected),
            message=message, evidence=evidence,
        ))
