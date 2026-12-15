from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session, aliased, selectinload

from ..utils.files import DOCUMENT_FORMATS, FileError, StoredFile
from ..models import Decompte, DecompteEvent, User
from ..services.workflow import Deposit, INVOICE_FIELDS, Workflow, WorkflowError, statement_identity
from ..schemas.forms import form_contract
from ..views.rendering import render
from ..views.statements import statement_page
from ..utils.http import (
    ActiveUser, Database, Form, MarketFilter, RecordId, field, input_values, private_original, redirect,
    store_for, upload_field,
)
from .markets import market_scope, markets_for, require_market


router = APIRouter(tags=["Décomptes et factures"], default_response_class=HTMLResponse)
STATUSES = (
    "RECU", "EXTRACTION_EN_COURS", "EXTRACTION_ECHOUEE", "A_CONTROLER",
    "A_CORRIGER", "BLOQUE", "EN_ALERTE", "CONFORME", "VALIDE", "REJETE",
)
PAGE_SIZE = 20


def require_statement(db: Session, user: User, statement_id: int) -> Decompte:
    if not user.can_review:
        raise HTTPException(403)
    record = db.scalar(select(Decompte).where(Decompte.id == statement_id, Decompte.marche_id.in_(market_scope(user))))
    if record is None:
        raise HTTPException(404, "Ce décompte est introuvable.")
    return record


def statements_for(user: User, market_id: int | None = None, *, include_withdrawn: bool = False):
    query = select(Decompte).where(Decompte.marche_id.in_(market_scope(user)))
    if market_id is not None:
        query = query.where(Decompte.marche_id == market_id)
    if not include_withdrawn:
        query = query.where(~exists(select(DecompteEvent.id).where(
            DecompteEvent.decompte_id == Decompte.id, DecompteEvent.action == "RETRAIT",
        )))
    return query


def newer_statement_exists():
    newer = aliased(Decompte)
    return exists(select(newer.id).where(
        newer.marche_id == Decompte.marche_id, newer.period == Decompte.period,
        newer.version > Decompte.version,
    ))


def dashboard_page(request: Request, db: Session, user: User, market_id: int | None = None, **context):
    markets = markets_for(db, user)
    selected = next((market for market in markets if market.id == market_id), None)
    query = statements_for(user)
    pending = query.where(Decompte.status.not_in(("VALIDE", "REJETE")), ~newer_statement_exists())
    validated = query.where(Decompte.status == "VALIDE", Decompte.superseded_at.is_(None))
    counts = {
        key: db.scalar(select(func.count()).select_from(statement.subquery()))
        for key, statement in (("all", query), ("pending", pending), ("validated", validated))
    }
    statements = db.scalars(
        statements_for(user, selected.id if selected else None)
        .options(selectinload(Decompte.marche)).order_by(Decompte.id.desc()).limit(8)
    ).all()
    return render(
        request, "dashboard", user, markets=markets, statements=statements, counts=counts,
        selected_market=selected, delete_identity=statement_identity, **context,
    )


def statement_error(request: Request, db: Session, user: User, statement_id: int, error: WorkflowError, *,
                    error_field: str | None = None, **context):
    db.rollback()
    if error.status_code in (403, 404):
        raise HTTPException(error.status_code, str(error)) from error
    return statement_page(
        request, db, user, require_statement(db, user, statement_id),
        status_code=error.status_code, errors={error_field or error.field: str(error)}, **context,
    )


@router.get("/dashboard")
def dashboard(request: Request, db: Database, user: ActiveUser, marche_id: MarketFilter = None, period: str = ""):
    if user.can_create_market:
        return redirect("/marches")
    if marche_id is not None:
        require_market(db, user, marche_id)
    return dashboard_page(request, db, user, marche_id, values={"period_1": period[:7]})


@router.get("/decomptes")
def statement_index(
    request: Request, db: Database, user: ActiveUser, marche_id: MarketFilter = None, status: str = "", page: int = 1,
):
    if not user.can_review:
        raise HTTPException(403)
    market = require_market(db, user, marche_id) if marche_id is not None else None
    query = statements_for(user, marche_id, include_withdrawn=status == Decompte.REJETE)
    if status in STATUSES:
        query = query.where(Decompte.status == status)
    else:
        status = ""
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(page, 1), pages)
    records = db.scalars(
        query.options(selectinload(Decompte.marche)).order_by(Decompte.id.desc())
        .offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE)
    ).all()
    return render(
        request, "statements", user, statements=records, markets=markets_for(db, user),
        selected_market=market, status=status, statuses=STATUSES, can_deposit=user.can_deposit,
        page=page, pages=pages, total=total, delete_identity=statement_identity,
    )

@router.post("/decomptes", openapi_extra=form_contract("marche_id", "period", files=("invoice",), required_files=("file",)))
@router.post(
    "/decomptes/traiter",
    description="Envoyez au moins un couple décompte et période au même indice.",
    openapi_extra=form_contract(
        "marche_id",
        optional=tuple(f"period_{i}" for i in range(1, 6)),
        files=tuple(f"{field}_{i}" for i in range(1, 6) for field in ("decompte", "invoice")),
    ),
)
def statement_deposit(request: Request, db: Database, user: ActiveUser, form: Form):
    if not user.can_deposit:
        raise HTTPException(403)
    market_id = field(form, "marche_id")
    if not market_id.isascii() or not market_id.isdecimal() or len(market_id) > 18:
        return dashboard_page(request, db, user, status_code=422, errors={"marche_id": "Sélectionnez un marché."})
    market = require_market(db, user, int(market_id))
    if request.url.path == "/decomptes":
        rows = [(field(form, "period"), upload_field(form, "file"), upload_field(form, "invoice"))]
    else:
        rows = [
            (field(form, f"period_{index}"), upload_field(form, f"decompte_{index}"), upload_field(form, f"invoice_{index}"))
            for index in range(1, 6)
        ]
    values = {f"period_{index}": period for index, (period, _, _) in enumerate(rows, 1)}
    store = store_for(request)
    stored: list[StoredFile] = []
    records = None
    documents = []
    error_key = "documents"
    try:
        for index, (period, file, invoice) in enumerate(rows, 1):
            if file is None:
                if invoice is not None:
                    raise WorkflowError(f"Ajoutez le décompte associé à la facture de la ligne {index}.", "documents")
                continue
            error_key = f"decompte_{index}"
            statement_file = store.save(file, "decomptes")
            stored.append(statement_file)
            invoice_file = None
            if invoice is not None:
                error_key = f"invoice_{index}"
                invoice_file = store.save(invoice, "factures")
                stored.append(invoice_file)
            documents.append(Deposit(period, statement_file, invoice_file))
        if not documents:
            raise WorkflowError("Ajoutez au moins un décompte.", "documents")
        records = Workflow(db, store).deposit_batch(user, market.id, documents)
    except (FileError, WorkflowError) as error:
        if isinstance(error, WorkflowError) and error.status_code in (403, 404):
            raise HTTPException(error.status_code, str(error)) from error
        key = error_key if isinstance(error, FileError) else "documents"
        return dashboard_page(request, db, user, market.id, status_code=422, errors={key: str(error)}, values=values)
    finally:
        if records is None:
            for original in stored:
                store.delete(original.path)
    path = f"/decomptes/{records[0].id}" if len(records) == 1 else f"/decomptes?marche_id={market.id}"
    return redirect(path, request, "Le traitement a été lancé.")

@router.get("/decomptes/{statement_id}")
def statement_detail(request: Request, db: Database, user: ActiveUser, statement_id: RecordId):
    return statement_page(request, db, user, require_statement(db, user, statement_id))

@router.get("/decomptes/{statement_id}/original", response_class=FileResponse)
def original_statement(request: Request, db: Database, user: ActiveUser, statement_id: RecordId):
    record = require_statement(db, user, statement_id)
    return private_original(request, record.file_path, record.file_name)

@router.get("/decomptes/{statement_id}/facture/original", response_class=FileResponse)
def original_invoice(request: Request, db: Database, user: ActiveUser, statement_id: RecordId):
    require_statement(db, user, statement_id)
    invoice = Workflow(db, store_for(request)).current_invoice(statement_id)
    if invoice is None:
        raise HTTPException(404)
    return private_original(request, invoice.file_path, invoice.file_name)

@router.post("/decomptes/{statement_id}/extraire", openapi_extra=form_contract())
def retry_statement(request: Request, db: Database, user: ActiveUser, statement_id: RecordId, form: Form):
    try:
        Workflow(db, store_for(request)).retry(user, statement_id)
    except WorkflowError as error:
        return statement_error(request, db, user, statement_id, error)
    return redirect(f"/decomptes/{statement_id}", request, "L’extraction a été relancée.")

@router.post("/decomptes/{statement_id}/recontroler", openapi_extra=form_contract())
def recheck_statement(request: Request, db: Database, user: ActiveUser, statement_id: RecordId, form: Form):
    try:
        Workflow(db, store_for(request)).recheck(user, statement_id)
    except WorkflowError as error:
        return statement_error(request, db, user, statement_id, error, error_field="recheck")
    return redirect(f"/decomptes/{statement_id}", request, "Le décompte a été contrôlé à nouveau.")

@router.post("/decomptes/{statement_id}/confirmer-lecture", openapi_extra=form_contract())
def confirm_statement(request: Request, db: Database, user: ActiveUser, statement_id: RecordId, form: Form):
    try:
        Workflow(db, store_for(request)).confirm_extraction(user, statement_id)
    except WorkflowError as error:
        return statement_error(request, db, user, statement_id, error, error_field="lines")
    return redirect(f"/decomptes/{statement_id}", request, "La lecture a été confirmée et les contrôles relancés.")

@router.post("/decomptes/{statement_id}/decision", openapi_extra=form_contract("decision", optional=("justification",)))
def decide_statement(request: Request, db: Database, user: ActiveUser, statement_id: RecordId, form: Form):
    try:
        Workflow(db, store_for(request)).decide(user, statement_id, field(form, "decision"), field(form, "justification"))
    except WorkflowError as error:
        return statement_error(request, db, user, statement_id, error, values=input_values(form, ("decision", "justification")))
    return redirect(f"/decomptes/{statement_id}", request, "La décision a été enregistrée.")

@router.post("/decomptes/{statement_id}/supprimer", openapi_extra=form_contract("statement_identity"))
def delete_statement(request: Request, db: Database, user: ActiveUser, statement_id: RecordId, form: Form):
    if not user.can_review:
        raise HTTPException(403)
    try:
        recheck_required = Workflow(db, store_for(request)).delete_statement(
            user, statement_id, field(form, "statement_identity"),
        )
    except WorkflowError as error:
        return statement_error(request, db, user, statement_id, error, error_field="deletion")
    notice = ("Le décompte a été supprimé. Les décomptes validés qui en dépendaient sont à contrôler."
              if recheck_required else "Le décompte a été supprimé.")
    return redirect("/decomptes", request, notice)

@router.post("/decomptes/{statement_id}/facture", openapi_extra=form_contract(required_files=("invoice",)))
def attach_invoice(request: Request, db: Database, user: ActiveUser, statement_id: RecordId, form: Form):
    require_statement(db, user, statement_id)
    if not user.can_deposit:
        raise HTTPException(403)
    store = store_for(request)
    try:
        upload = upload_field(form, "invoice")
        if upload is None:
            raise FileError(f"Sélectionnez une facture au format {DOCUMENT_FORMATS}.")
        stored = store.save(upload, "factures")
        Workflow(db, store).attach_invoice(user, statement_id, stored)
    except FileError as error:
        return statement_error(request, db, user, statement_id, WorkflowError(str(error), "invoice"))
    except WorkflowError as error:
        return statement_error(request, db, user, statement_id, error)
    return redirect(f"/decomptes/{statement_id}", request, "Le traitement de la facture a été lancé.")

@router.post("/decomptes/{statement_id}/facture/verifier", openapi_extra=form_contract("invoice_id", "amount_ht", "amount_ttc", optional=("vat_rate", "vat_amount")))
def review_invoice(request: Request, db: Database, user: ActiveUser, statement_id: RecordId, form: Form):
    if not user.can_review:
        raise HTTPException(403)
    values = input_values(form, INVOICE_FIELDS)
    invoice_id = field(form, "invoice_id")
    try:
        if not invoice_id.isascii() or not invoice_id.isdecimal() or len(invoice_id) > 18:
            raise WorkflowError("Sélectionnez la facture à contrôler.", "invoice_id")
        Workflow(db, store_for(request)).review_invoice(user, statement_id, int(invoice_id), values)
    except WorkflowError as error:
        return statement_error(request, db, user, statement_id, error, values=values)
    return redirect(f"/decomptes/{statement_id}", request, "Les totaux de la facture ont été contrôlés.")
