from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
from sqlalchemy import exists, or_, select
from sqlalchemy.orm import Session

from ..db import accessible_markets
from ..utils.files import BOARD_ACCEPT, FileError
from ..models import Decompte, Marche, MarcheVersion, User
from ..services.market_actions import market_has_statements, market_identity, remove_market, update_market
from ..services.markets import MarketError, assign_bureau, bureau_account, create_market, market_details
from ..services.workflow import WorkflowError
from ..schemas.forms import form_contract
from ..views.rendering import render
from ..utils.http import (
    ActiveUser, Database, Form, RecordId, field, input_values, private_original, redirect, store_for, upload_field,
)


router = APIRouter(tags=["Marchés"], default_response_class=HTMLResponse)
MARKET_DETAIL_FIELDS = ("reference", "name", "client", "prestataire", "amount_ht", "starts_on", "due_on")
MARKET_FIELDS = (*MARKET_DETAIL_FIELDS, "bureau_id")


def market_scope(user: User):
    return accessible_markets(user).with_only_columns(Marche.id)


def market_creation_page(request: Request, db: Session, user: User, **context):
    return render(request, "market_new", user, bureaus=bureau_accounts(db), board_accept=BOARD_ACCEPT, **context)


def market_edit_page(request: Request, db: Session, user: User, market: Marche, **context):
    context.setdefault("values", {field: str(value) if (value := getattr(market, field)) is not None else ""
                                  for field in MARKET_DETAIL_FIELDS})
    return render(request, "market_edit", user, market=market,
                  starts_locked=market_has_statements(db, market.id), market_identity=market_identity(market), **context)


def bureau_accounts(db: Session):
    return db.scalars(select(User).where(User.role == User.BUREAU_ORDRE).order_by(User.name, User.id)).all()


def market_page(request: Request, db: Session, user: User, market: Marche, **context):
    assigned = [member for member in market.users if member.role == User.BUREAU_ORDRE] if user.can_create_market else []
    bureaus = [member for member in bureau_accounts(db) if member not in assigned] if user.can_create_market else []
    return render(
        request, "market", user, market=market, versions=market.versions, can_deposit=user.can_deposit,
        can_assign=user.can_create_market, assigned=assigned, bureaus=bureaus,
        can_delete_market=user.can_create_market and not market_has_statements(db, market.id),
        market_identity=market_identity(market) if user.can_create_market else None, **context,
    )


def markets_for(db: Session, user: User) -> list[Marche]:
    return list(db.scalars(accessible_markets(user).order_by(Marche.reference)))


def require_market(db: Session, user: User, market_id: int) -> Marche:
    market = db.scalar(accessible_markets(user).where(Marche.id == market_id))
    if market is None:
        raise HTTPException(404, "Ce marché est introuvable.")
    return market


@router.get("/marches")
def market_index(request: Request, db: Database, user: ActiveUser, q: str = "", gestion: str = ""):
    query = accessible_markets(user)
    q = q.strip()[:150]
    if q:
        query = query.where(or_(*(column.icontains(q, autoescape=True) for column in (
            Marche.reference, Marche.name, Marche.client, Marche.prestataire,
        ))))
    markets = db.scalars(query.order_by(Marche.reference)).all()
    deletable = set()
    if markets and user.can_create_market:
        deletable = set(db.scalars(accessible_markets(user).with_only_columns(Marche.id).where(
            ~exists(select(Decompte.id).where(Decompte.marche_id == Marche.id)),
        )))
    return render(request, "markets", user, markets=markets, can_create=user.can_create_market, q=q,
                  deletable_market_ids=deletable, mode=gestion if gestion in {"modifier", "supprimer"} else "",
                  market_identities={market.id: market_identity(market) for market in markets if market.id in deletable})

@router.get("/marches/creer")
def market_form(request: Request, db: Database, user: ActiveUser):
    if not user.can_create_market:
        raise HTTPException(403)
    return market_creation_page(request, db, user)

@router.post("/marches", openapi_extra=form_contract(*MARKET_FIELDS, required_files=("file",)))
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

@router.get("/marches/{market_id}")
def market_detail(request: Request, db: Database, user: ActiveUser, market_id: RecordId):
    market = require_market(db, user, market_id)
    return market_page(request, db, user, market)

@router.get("/marches/{market_id}/modifier")
def market_edit(request: Request, db: Database, user: ActiveUser, market_id: RecordId):
    if not user.can_create_market:
        raise HTTPException(403)
    return market_edit_page(request, db, user, require_market(db, user, market_id))

@router.post("/marches/{market_id}/modifier", openapi_extra=form_contract(
    "market_identity", "reference", "name", "client", "prestataire", "amount_ht", "due_on", optional=("starts_on",),
))
def market_update(request: Request, db: Database, user: ActiveUser, market_id: RecordId, form: Form):
    if not user.can_create_market:
        raise HTTPException(403)
    market = require_market(db, user, market_id)
    values = input_values(form, MARKET_DETAIL_FIELDS)
    try:
        update_market(db, user, market.id, field(form, "market_identity"), values)
    except MarketError as error:
        return market_edit_page(request, db, user, market, status_code=422, values=values,
                                errors={error.field: str(error)})
    except WorkflowError as error:
        if error.status_code == 409:
            return market_edit_page(request, db, user, market, status_code=409,
                                    errors={"market_identity": str(error)})
        raise HTTPException(error.status_code, str(error)) from error
    return redirect(f"/marches/{market_id}", request, "Le marché a été modifié.")

@router.post("/marches/{market_id}/supprimer", openapi_extra=form_contract("market_identity"))
def market_delete(request: Request, db: Database, user: ActiveUser, market_id: RecordId, form: Form):
    if not user.can_create_market:
        raise HTTPException(403)
    market = require_market(db, user, market_id)
    try:
        remove_market(db, user, market.id, field(form, "market_identity"), store_for(request))
    except WorkflowError as error:
        if error.status_code != 409:
            raise HTTPException(error.status_code, str(error)) from error
        return market_page(request, db, user, market, status_code=409, errors={"market_delete": str(error)})
    return redirect("/marches", request, "Le marché a été supprimé.")

@router.post("/marches/{market_id}/bureau", openapi_extra=form_contract("bureau_id"))
def assign_market(request: Request, db: Database, user: ActiveUser, market_id: RecordId, form: Form):
    if not user.can_create_market:
        raise HTTPException(403)
    market = require_market(db, user, market_id)
    try:
        assign_bureau(db, market.id, bureau_account(db, field(form, "bureau_id")))
    except MarketError as error:
        return market_page(request, db, user, market, status_code=422, errors={error.field: str(error)})
    return redirect(f"/marches/{market.id}", request, "Le marché a été attribué à l’agent du Bureau d’ordre.")

@router.get("/marches/{market_id}/bordereaux/{version_id}/original", response_class=FileResponse)
def original_board(request: Request, db: Database, user: ActiveUser, market_id: RecordId, version_id: RecordId):
    require_market(db, user, market_id)
    version = db.scalar(select(MarcheVersion).where(MarcheVersion.id == version_id, MarcheVersion.marche_id == market_id))
    if version is None:
        raise HTTPException(404)
    return private_original(request, version.source_file_path, version.source_file_name)
