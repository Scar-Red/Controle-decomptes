import logging

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..db import Decompte, Marche, MarcheLine, MarcheVersion, User, can_access_market, lock_market, marche_user
from ..utils.files import FileError, FileStore
from .markets import MarketError, market_details
from .workflow import WorkflowError, transaction


logger = logging.getLogger(__name__)


def market_identity(market: Marche) -> str:
    created = market.created_at.isoformat() if market.created_at else ""
    return f"{market.id}:{created}"


def managed_market(db: Session, user: User, market_id: int, expected_identity: str) -> Marche:
    if not user.can_create_market:
        raise WorkflowError("Vous n’avez pas accès à la gestion des marchés.", status_code=403)
    market = lock_market(db, market_id)
    if market is None or not can_access_market(db, user, market_id):
        raise WorkflowError("Ce marché est introuvable.", status_code=404)
    if expected_identity != market_identity(market):
        raise WorkflowError("Le formulaire a expiré. Vérifiez le marché affiché avant de renouveler l’action.",
                            status_code=409)
    return market


def market_has_statements(db: Session, market_id: int) -> bool:
    return db.scalar(select(Decompte.id).where(Decompte.marche_id == market_id).limit(1)) is not None


def update_market(db: Session, user: User, market_id: int, expected_identity: str, values: dict[str, str]) -> None:
    reference = None
    try:
        with transaction(db):
            market = managed_market(db, user, market_id, expected_identity)
            details = market_details(values, allow_missing_start=market.starts_on is None)
            reference = details["reference"]
            starts_on = details["starts_on"]
            if starts_on != market.starts_on:
                if market_has_statements(db, market_id):
                    raise MarketError("starts_on", "La date de démarrage est verrouillée dès le premier dépôt.")
                if starts_on is None:
                    raise MarketError("starts_on", "Saisissez une date valide.")
                if any(version.number != 1 and version.effective_on <= starts_on for version in market.versions):
                    raise MarketError("starts_on", "La date de démarrage doit précéder les versions du bordereau.")
                initial = next((version for version in market.versions if version.number == 1), None)
                if initial is not None:
                    initial.effective_on = starts_on
            for field, value in details.items():
                setattr(market, field, value)
    except IntegrityError as error:
        if reference and db.scalar(select(Marche.id).where(Marche.id != market_id, Marche.reference == reference)) is not None:
            raise MarketError("reference", "Un marché existe déjà avec ce code.") from error
        raise


def remove_market(db: Session, user: User, market_id: int, expected_identity: str, store: FileStore) -> None:
    with transaction(db):
        market = managed_market(db, user, market_id, expected_identity)
        if market_has_statements(db, market.id):
            raise WorkflowError("Ce marché contient des décomptes. Il ne peut pas être supprimé.", status_code=409)
        originals = {version.source_file_path for version in market.versions
                     if version.source_file_path and version.source_file_path.startswith("bordereaux/")}
        versions = select(MarcheVersion.id).where(MarcheVersion.marche_id == market.id)
        db.execute(delete(MarcheLine).where(MarcheLine.marche_version_id.in_(versions)))
        db.execute(delete(MarcheVersion).where(MarcheVersion.marche_id == market.id))
        db.execute(marche_user.delete().where(marche_user.c.marche_id == market.id))
        db.execute(delete(Marche).where(Marche.id == market.id))
    for path in originals:
        if db.scalar(select(MarcheVersion.id).where(MarcheVersion.source_file_path == path).limit(1)) is not None:
            continue
        try:
            store.delete(path)
        except (FileError, OSError):
            logger.warning("Le bordereau du marché supprimé %s n’a pas pu être retiré du stockage.", market_id)
