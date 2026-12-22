from collections import defaultdict
from decimal import Decimal

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Decompte, User
from ..services.workflow import RETRY_STATUSES, Workflow, invoice_statement_comparison, scan_confirmation_issue, statement_identity
from ..utils.values import decimal_string, normalize_code
from ..utils.http import store_for
from .rendering import render


SEVERITY_ORDER = {"BLOCAGE": 1, "ERREUR": 2, "ECART": 3, "ALERTE": 4, "REVUE": 5}


def locate_findings(lines: list[dict], findings: list[dict]) -> tuple[dict[int, list[dict]], list[dict]]:
    rows = defaultdict(list)
    for position, line in enumerate(lines, 1):
        if code := line.get("code"):
            rows[normalize_code(code)].append(position)
    result = defaultdict(list)
    general = []
    for finding in findings:
        if isinstance(finding, str):
            finding = {"message": finding}
        if not isinstance(finding, dict):
            continue
        evidence = finding.get("evidence")
        position = evidence.get("line") if isinstance(evidence, dict) else None
        code = finding.get("code") or ""
        linked = [position] if type(position) is int and 1 <= position <= len(lines) else rows[normalize_code(code)]
        entry = {
            **finding,
            "severity": finding.get("severity") or "REVUE",
            "message": finding.get("message") or "Donnée à vérifier dans le document original.",
        }
        if not linked and entry not in general:
            general.append(entry)
        for number in linked:
            if entry not in result[number]:
                result[number].append(entry)
    for entries in result.values():
        entries.sort(key=lambda entry: SEVERITY_ORDER.get(entry["severity"], 99))
    return result, general


def statement_page(request: Request, db: Session, user: User, record: Decompte, **context):
    workflow = Workflow(db, store_for(request))
    invoice = workflow.current_invoice(record.id)
    versions = db.scalars(select(Decompte).where(
        Decompte.marche_id == record.marche_id, Decompte.period == record.period, Decompte.id != record.id,
    ).order_by(Decompte.version.desc())).all()
    lines = [{**line, "row_number": position} for position, line in enumerate(record.lines or [], 1)]
    previous_statement = workflow.previous_statement_reference(record)
    issues, anomalies = record.issues or [], record.anomalies or []
    if previous_statement["stale"]:
        anomalies = [item for item in anomalies if not isinstance(item, dict) or item.get("rule") != "RM-04"]
    line_findings, general_findings = locate_findings(lines, [*anomalies, *issues])
    total_findings = [entry for entry in general_findings if entry.get("rule") == "RM-08"]
    declared_totals = {entry.get("page"): entry.get("amount_ht") for entry in record.totals or ()}
    amounts_by_scope = defaultdict(list)
    for line in lines:
        amount = decimal_string(line.get("amount"))
        value = Decimal(amount) if amount is not None else None
        amounts_by_scope[None].append(value)
        if page := line.get("page"):
            amounts_by_scope[page].append(value)
    page_numbers = sorted((declared_totals.keys() | amounts_by_scope.keys()) - {None})
    totals_by_scope = []
    for page in (None, *page_numbers):
        if page not in declared_totals and (page not in amounts_by_scope or (page is not None and len(page_numbers) == 1)):
            continue
        amounts = amounts_by_scope.get(page, [])
        totals_by_scope.append({
            "page": page, "declared": declared_totals.get(page),
            "calculated": sum(amounts) if amounts and None not in amounts else None,
        })
    editable = workflow.can_edit(record)
    can_edit = editable and user.can_review
    invoice_comparison = invoice_statement_comparison(record, invoice)
    withdrawn = any(event.action == "RETRAIT" for event in record.events)
    return render(
        request, "statement", user, statement=record, market=record.marche,
        version=record.marche_version, versions=versions, events=record.events, invoice=invoice,
        lines=lines, findings_by_line=line_findings,
        general_findings=[entry for entry in general_findings if entry.get("rule") != "RM-08"],
        declared_totals=declared_totals, totals_by_scope=totals_by_scope,
        page_numbers=page_numbers, total_findings=total_findings,
        invoice_comparison=invoice_comparison, previous_statement=previous_statement,
        can_decide=can_edit, can_deposit=user.can_deposit, delete_identity=statement_identity,
        can_confirm_extraction=can_edit and bool(lines) and any(map(scan_confirmation_issue, issues)),
        can_attach_invoice=user.can_deposit and workflow.can_attach_invoice(record),
        can_recheck=can_edit and bool(lines),
        withdrawn=withdrawn,
        can_review_invoice=can_edit and invoice is not None and invoice.status == "A_CONTROLER",
        can_retry=editable and user.can_deposit and record.status in RETRY_STATUSES
        and not previous_statement.get("reading"),
        processing=not withdrawn and (record.status == "EXTRACTION_EN_COURS" or previous_statement.get("reading") or
                                      (invoice is not None and invoice.status == "EN_ATTENTE")),
        checked=bool(record.lines) and not issues and not previous_statement.get("pending")
        and not previous_statement.get("retry") and not previous_statement["stale"]
        and record.status not in {"RECU", "EXTRACTION_EN_COURS", "EXTRACTION_ECHOUEE"}
        and any(event.action == "CONTROLE" for event in record.events),
        **context,
    )
