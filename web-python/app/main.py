import os
from collections import defaultdict
from decimal import Decimal
from typing import Annotated

from fastapi import FastAPI, HTTPException, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles
from pydantic import BeforeValidator
from sqlalchemy import exists, func, or_, select, text
from sqlalchemy.orm import Session, aliased, selectinload
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from .accounts import router as accounts
from .auth import current_user
from .db import Decompte, Marche, MarcheVersion, SessionLocal, User, accessible_markets
from .extraction_preview import router as extraction_preview
from .files import BOARD_ACCEPT, DOCUMENT_FORMATS, FileError, FileStore, StoredFile
from .markets import MarketError, assign_bureau, bureau_account, create_market, market_details
from .values import decimal_string, normalize_code
from .web import (
    APP_DIR, ActiveUser, Database, Form, WebLimits, error_page, field, input_values,
    private_original, redirect, render, storage_root, store_for,
)
from .workflow import Deposit, INVOICE_FIELDS, NUMERIC_FIELDS, RETRY_STATUSES, Workflow, WorkflowError, invoice_statement_difference


STATUSES = (
    "RECU", "EXTRACTION_EN_COURS", "EXTRACTION_ECHOUEE", "A_CONTROLER",
    "A_CORRIGER", "BLOQUE", "EN_ALERTE", "CONFORME", "VALIDE", "REJETE",
)
MARKET_FIELDS = ("reference", "name", "client", "prestataire", "amount_ht", "starts_on", "due_on", "bureau_id")
LINE_FIELDS = ("code", "family", "subfamily", "designation", "unit", *NUMERIC_FIELDS, "page")
SEVERITY_ORDER = {"BLOCAGE": 1, "ERREUR": 2, "ECART": 3, "ALERTE": 4, "REVUE": 5}
PAGE_SIZE = 20
RecordId = Annotated[int, Path(ge=1, le=2**63 - 1)]
MarketFilter = Annotated[int | None, Query(ge=1, le=2**63 - 1), BeforeValidator(lambda value: None if value == "" else value)]


def market_scope(user: User):
    return accessible_markets(user).with_only_columns(Marche.id)


def market_creation_page(request: Request, db: Session, user: User, **context):
    return render(request, "market_new", user, bureaus=bureau_accounts(db), board_accept=BOARD_ACCEPT, **context)


def bureau_accounts(db: Session):
    return db.scalars(select(User).where(User.role == User.BUREAU_ORDRE).order_by(User.name, User.id)).all()


def market_page(request: Request, db: Session, user: User, market: Marche, **context):
    assigned = [member for member in market.users if member.role == User.BUREAU_ORDRE] if user.can_create_market else []
    bureaus = [member for member in bureau_accounts(db) if member not in assigned] if user.can_create_market else []
    return render(
        request, "market", user, market=market, versions=market.versions, can_deposit=user.can_deposit,
        can_assign=user.can_create_market, assigned=assigned, bureaus=bureaus, **context,
    )


def markets_for(db: Session, user: User) -> list[Marche]:
    return list(db.scalars(accessible_markets(user).order_by(Marche.reference)))


def require_market(db: Session, user: User, market_id: int) -> Marche:
    market = db.scalar(accessible_markets(user).where(Marche.id == market_id))
    if market is None:
        raise HTTPException(404, "Ce marché est introuvable.")
    return market


def require_statement(db: Session, user: User, statement_id: int) -> Decompte:
    if not user.can_review:
        raise HTTPException(403)
    record = db.scalar(select(Decompte).where(Decompte.id == statement_id, Decompte.marche_id.in_(market_scope(user))))
    if record is None:
        raise HTTPException(404, "Ce décompte est introuvable.")
    return record


def statements_for(user: User, market_id: int | None = None):
    query = select(Decompte).where(Decompte.marche_id.in_(market_scope(user)))
    if market_id is not None:
        query = query.where(Decompte.marche_id == market_id)
    return query


def dashboard_page(request: Request, db: Session, user: User, market_id: int | None = None, **context):
    markets = markets_for(db, user)
    selected = next((market for market in markets if market.id == market_id), None)
    query = statements_for(user)
    newer = aliased(Decompte)
    pending = query.where(
        Decompte.status.not_in(("VALIDE", "REJETE")),
        ~exists(select(newer.id).where(
            newer.marche_id == Decompte.marche_id, newer.period == Decompte.period,
            newer.version > Decompte.version,
        )),
    )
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
        selected_market=selected, **context,
    )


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
    issues, anomalies = record.issues or [], record.anomalies or []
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
    return render(
        request, "statement", user, statement=record, market=record.marche,
        version=record.marche_version, versions=versions, events=record.events, invoice=invoice,
        lines=lines, findings_by_line=line_findings,
        general_findings=[entry for entry in general_findings if entry.get("rule") != "RM-08"],
        declared_totals=declared_totals, totals_by_scope=totals_by_scope,
        page_numbers=page_numbers, total_findings=total_findings,
        invoice_difference=invoice_statement_difference(record, invoice),
        can_edit=can_edit, can_decide=can_edit, can_deposit=user.can_deposit,
        can_attach_invoice=editable and user.can_deposit,
        can_review_invoice=can_edit and invoice is not None and invoice.status == "A_CONTROLER",
        can_retry=editable and user.can_deposit and record.status in RETRY_STATUSES,
        processing=record.status == "EXTRACTION_EN_COURS" or (invoice is not None and invoice.status == "EN_ATTENTE"),
        checked=bool(record.lines) and not issues
        and record.status not in {"RECU", "EXTRACTION_EN_COURS", "EXTRACTION_ECHOUEE"}
        and any(event.action == "CONTROLE" for event in record.events),
        **context,
    )


def statement_error(request: Request, db: Session, user: User, statement_id: int, error: WorkflowError, **context):
    db.rollback()
    if error.status_code in (403, 404):
        raise HTTPException(error.status_code, str(error)) from error
    return statement_page(
        request, db, user, require_statement(db, user, statement_id),
        status_code=error.status_code, errors={error.field: str(error)}, **context,
    )


def upload_field(form: Form, key: str) -> UploadFile | None:
    value = form.get(key)
    return value if isinstance(value, UploadFile) and value.filename else None


def create_app() -> FastAPI:
    app = FastAPI(title="Contrôle des décomptes", docs_url=None, redoc_url=None, openapi_url=None)
    secret = os.getenv("CONTROLE_APP_KEY") or os.getenv("APP_KEY")
    if not secret:
        raise RuntimeError("Définissez CONTROLE_APP_KEY avant de lancer le serveur.")
    app.state.secret = secret
    app.state.store = FileStore(storage_root())
    app.add_middleware(WebLimits)
    app.add_middleware(
        SessionMiddleware, secret_key=secret, session_cookie="controle_session",
        same_site="lax", https_only=os.getenv("CONTROLE_COOKIE_SECURE") == "1", max_age=7200,
    )
    app.mount("/static", StaticFiles(directory=APP_DIR / "static"), name="static")
    app.include_router(accounts)
    app.include_router(extraction_preview)
    register_pages(app)
    return app


def register_pages(app: FastAPI):
    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        def respond():
            with SessionLocal() as db:
                return error_page(request, exc, db)

        return await run_in_threadpool(respond)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError):
        return await http_error(request, StarletteHTTPException(422))

    @app.get("/up")
    def health(db: Database):
        db.execute(text("SELECT 1"))
        return {"status": "ok"}

    @app.get("/")
    def home(request: Request, db: Database):
        if current_user(request, db):
            return redirect("/dashboard")
        return render(request, "home")

    @app.get("/dashboard")
    def dashboard(request: Request, db: Database, user: ActiveUser, marche_id: MarketFilter = None, period: str = ""):
        if user.can_create_market:
            return redirect("/marches")
        if marche_id is not None:
            require_market(db, user, marche_id)
        return dashboard_page(request, db, user, marche_id, values={"period_1": period[:7]})

    @app.get("/marches")
    def market_index(request: Request, db: Database, user: ActiveUser, q: str = ""):
        query = accessible_markets(user)
        q = q.strip()[:150]
        if q:
            query = query.where(or_(*(column.icontains(q, autoescape=True) for column in (
                Marche.reference, Marche.name, Marche.client, Marche.prestataire,
            ))))
        markets = db.scalars(query.order_by(Marche.reference)).all()
        return render(request, "markets", user, markets=markets, can_create=user.can_create_market, q=q)

    @app.get("/marches/creer")
    def market_form(request: Request, db: Database, user: ActiveUser):
        if not user.can_create_market:
            raise HTTPException(403)
        return market_creation_page(request, db, user)

    @app.post("/marches")
    def market_save(request: Request, db: Database, user: ActiveUser, form: Form):
        if not user.can_create_market:
            raise HTTPException(403)
        values = input_values(form, MARKET_FIELDS)
        store = store_for(request)
        stored = None
        saved = False
        try:
            details = market_details(values)
            bureau = bureau_account(db, values["bureau_id"])
            upload = upload_field(form, "file")
            if upload is None:
                raise MarketError("file", "Sélectionnez le fichier du bordereau.")
            stored = store.save(upload, "bordereaux", workbook=True)
            market = create_market(db, user, details, store, stored, bureau)
            saved = True
        except (MarketError, FileError) as error:
            return market_creation_page(
                request, db, user, status_code=422,
                values=values, errors={getattr(error, "field", "file"): str(error)},
            )
        finally:
            if stored is not None and not saved:
                store.delete(stored.path)
        return redirect(f"/marches/{market.id}", request, "Marché créé, bordereau importé et Bureau d’ordre affecté.")

    @app.get("/marches/{market_id}")
    def market_detail(request: Request, db: Database, user: ActiveUser, market_id: RecordId):
        market = require_market(db, user, market_id)
        return market_page(request, db, user, market)

    @app.post("/marches/{market_id}/bureau")
    def assign_market(request: Request, db: Database, user: ActiveUser, market_id: RecordId, form: Form):
        if not user.can_create_market:
            raise HTTPException(403)
        market = require_market(db, user, market_id)
        try:
            assign_bureau(db, market.id, bureau_account(db, field(form, "bureau_id")))
        except MarketError as error:
            return market_page(request, db, user, market, status_code=422, errors={error.field: str(error)})
        return redirect(f"/marches/{market.id}", request, "Le marché a été attribué à l’agent du Bureau d’ordre.")

    @app.get("/marches/{market_id}/bordereaux/{version_id}/original")
    def original_board(request: Request, db: Database, user: ActiveUser, market_id: RecordId, version_id: RecordId):
        require_market(db, user, market_id)
        version = db.scalar(select(MarcheVersion).where(MarcheVersion.id == version_id, MarcheVersion.marche_id == market_id))
        if version is None:
            raise HTTPException(404)
        return private_original(request, version.source_file_path, version.source_file_name)

    @app.get("/decomptes")
    def statement_index(
        request: Request, db: Database, user: ActiveUser, marche_id: MarketFilter = None, status: str = "", page: int = 1,
    ):
        if not user.can_review:
            raise HTTPException(403)
        market = require_market(db, user, marche_id) if marche_id is not None else None
        query = statements_for(user, marche_id)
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
            page=page, pages=pages, total=total,
        )

    @app.post("/decomptes")
    @app.post("/decomptes/traiter")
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

    @app.get("/decomptes/{statement_id}")
    def statement_detail(request: Request, db: Database, user: ActiveUser, statement_id: RecordId):
        return statement_page(request, db, user, require_statement(db, user, statement_id))

    @app.get("/decomptes/{statement_id}/original")
    def original_statement(request: Request, db: Database, user: ActiveUser, statement_id: RecordId):
        record = require_statement(db, user, statement_id)
        return private_original(request, record.file_path, record.file_name)

    @app.get("/decomptes/{statement_id}/facture/original")
    def original_invoice(request: Request, db: Database, user: ActiveUser, statement_id: RecordId):
        require_statement(db, user, statement_id)
        invoice = Workflow(db, store_for(request)).current_invoice(statement_id)
        if invoice is None:
            raise HTTPException(404)
        return private_original(request, invoice.file_path, invoice.file_name)

    @app.post("/decomptes/{statement_id}/extraire")
    def retry_statement(request: Request, db: Database, user: ActiveUser, statement_id: RecordId, form: Form):
        try:
            Workflow(db, store_for(request)).retry(user, statement_id)
        except WorkflowError as error:
            return statement_error(request, db, user, statement_id, error)
        return redirect(f"/decomptes/{statement_id}", request, "L’extraction a été relancée.")

    @app.post("/decomptes/{statement_id}/lignes")
    def review_statement(request: Request, db: Database, user: ActiveUser, statement_id: RecordId, form: Form):
        if not user.can_review:
            raise HTTPException(403)
        line_count = field(form, "line_count")
        lines = []
        if line_count.isascii() and line_count.isdecimal() and len(line_count) <= 4 and int(line_count) <= 2_010:
            for index in range(1, int(line_count) + 1):
                if form.get(f"delete_{index}"):
                    continue
                line = {key: field(form, f"{key}_{index}").strip() for key in LINE_FIELDS}
                if any(line.values()):
                    lines.append(line)
        total_amount = field(form, "declared_total_ht").strip()
        totals = [{"page": None, "amount_ht": total_amount}] if total_amount else []
        for page in range(1, 51):
            page_amount = field(form, f"page_total_{page}").strip()
            if page_amount:
                totals.append({"page": page, "amount_ht": page_amount})
        try:
            Workflow(db, store_for(request)).correct_lines(user, statement_id, lines, totals)
        except WorkflowError as error:
            return statement_error(
                request, db, user, statement_id, error, submitted_lines=lines,
                submitted_totals={total["page"]: total["amount_ht"] for total in totals},
            )
        return redirect(f"/decomptes/{statement_id}", request, "Les lignes ont été enregistrées et contrôlées.")

    @app.post("/decomptes/{statement_id}/decision")
    def decide_statement(request: Request, db: Database, user: ActiveUser, statement_id: RecordId, form: Form):
        try:
            Workflow(db, store_for(request)).decide(user, statement_id, field(form, "decision"), field(form, "justification"))
        except WorkflowError as error:
            return statement_error(request, db, user, statement_id, error, values=input_values(form, ("decision", "justification")))
        return redirect(f"/decomptes/{statement_id}", request, "La décision a été enregistrée.")

    @app.post("/decomptes/{statement_id}/facture")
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

    @app.post("/decomptes/{statement_id}/facture/verifier")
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
