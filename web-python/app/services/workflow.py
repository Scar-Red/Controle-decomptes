from __future__ import annotations

import hashlib
import logging
import os
import re
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

import httpx
from sqlalchemy import and_, case, delete, func, or_, select
from sqlalchemy.orm import Session

from ..db import (
    Decompte,
    DecompteEvent,
    DecompteInvoice,
    Marche,
    MarcheLine,
    MarcheVersion,
    PythonJob,
    User,
    can_access_market,
    lock_market,
    utcnow,
)
from ..utils.files import IMAGE_FORMATS, MAX_BATCH_SIZE, FileError
from ..utils.values import clean_input_decimal, decimal_string

if TYPE_CHECKING:
    from ..utils.files import FileStore, StoredFile

CLOSED_STATUSES = {"VALIDE", "REJETE"}
FINAL_STATUSES = {*CLOSED_STATUSES, "EXTRACTION_EN_COURS"}
RETRY_STATUSES = {"A_CONTROLER", "EXTRACTION_ECHOUEE"}
VALIDATABLE_STATUSES = {"CONFORME", "EN_ALERTE"}
HT_TOLERANCE = Decimal("100")
INVOICE_FIELDS = ("amount_ht", "vat_rate", "vat_amount", "amount_ttc")
INVOICE_CONTROL_PATH = "/internal/extract-invoice"
STATEMENT_CONTROL_PATH = "/internal/extract-statement"
PERIOD_PATTERN = re.compile(r"[1-9][0-9]{3}-(?:0[1-9]|1[0-2])")
INVOICE_FAILURE = "La lecture automatique de la facture a échoué. Vérifiez les totaux à partir de l’original."
logger = logging.getLogger(__name__)


class WorkflowError(ValueError):
    def __init__(self, message: str, field: str = "decision", status_code: int = 422):
        super().__init__(message)
        self.field = field
        self.status_code = status_code


class DocumentControlError(WorkflowError):
    pass


@dataclass(frozen=True)
class Deposit:
    period: str
    file: StoredFile
    invoice: StoredFile | None = None


STATEMENT_EXTRACTION_TIMEOUT = 630


class DocumentControl:
    def __init__(self, store: FileStore, base_url: str | None = None, extraction_timeout: float | None = None):
        self.store = store
        self.base_url = (base_url or os.environ.get("AI_SERVICE_URL") or "http://127.0.0.1:8001").rstrip("/")
        self.extraction_url = (os.environ.get("INVOICE_SERVICE_URL") or self.base_url).rstrip("/")
        self.extraction_timeout = extraction_timeout or float(os.environ.get("AI_SERVICE_TIMEOUT") or "240")

    def extract(self, name: str, path: str, sha256: str) -> dict:
        payload = self._extract_file(name, path, sha256, STATEMENT_CONTROL_PATH)
        return {
            "lines": self._object_list(payload, "lines"),
            "issues": self._object_list(payload, "issues"),
            "totals": self._object_list({"totals": [], **payload}, "totals"),
        }

    def extract_invoice(self, name: str, path: str, sha256: str) -> dict:
        payload = self._extract_file(name, path, sha256, INVOICE_CONTROL_PATH)
        fields, issues = payload.get("fields"), payload.get("issues")
        if not isinstance(fields, dict) or not isinstance(issues, list) or not all(isinstance(item, str) for item in issues):
            raise DocumentControlError("Le service de contrôle a renvoyé un résultat de facture illisible.")
        return {"fields": fields, "issues": issues}

    def extract_board(self, original: StoredFile) -> dict:
        return self._extract_file(original.name, original.path, original.sha256, "/extract-board")

    def extract_upload(
        self, name: str, document: BinaryIO, endpoint: str, *,
        params: dict[str, str] | None = None, timeout: float | None = None,
    ) -> dict:
        default_timeout = self.extraction_timeout
        if endpoint == STATEMENT_CONTROL_PATH:
            default_timeout = max(default_timeout, STATEMENT_EXTRACTION_TIMEOUT)
        return self._post(endpoint, timeout or default_timeout, files={"file": (name, document)}, params=params)

    def check(
        self, lines: list[dict], contract: list[dict], previous_statement: dict | None, totals: list[dict],
    ) -> list[dict]:
        payload = self._post("/check", 15, json={
            "lines": lines, "contract": contract, "previous_statement": previous_statement, "totals": totals,
        })
        anomalies = self._object_list(payload, "anomalies")
        if any(item.get("severity") not in ("BLOCAGE", "REVUE", "ERREUR", "ECART", "ALERTE") for item in anomalies):
            raise DocumentControlError("Le service de contrôle a renvoyé des anomalies illisibles.")
        return anomalies

    def _extract_file(self, name: str, path: str, sha256: str, endpoint: str) -> dict:
        try:
            with self.store.open_path(path).open("rb") as document:
                if hashlib.file_digest(document, "sha256").hexdigest() != sha256:
                    raise DocumentControlError("L’empreinte du document original ne correspond pas au dépôt.")
                document.seek(0)
                params = None
                if endpoint != "/extract-board":
                    extension = Path(name).suffix.lower()
                    if extension == ".xlsx":
                        params = {"legacy_xlsx": "true"}
                    elif extension in IMAGE_FORMATS:
                        params = {"legacy_image": "true"}
                return self.extract_upload(name, document, endpoint, params=params)
        except (OSError, ValueError) as error:
            if isinstance(error, WorkflowError):
                raise
            raise DocumentControlError("Le document original est introuvable.") from error

    def _post(self, endpoint: str, timeout: float, **data) -> dict:
        accounting_endpoint = endpoint in ("/extract-invoice", INVOICE_CONTROL_PATH, STATEMENT_CONTROL_PATH)
        base_url = self.extraction_url if accounting_endpoint else self.base_url
        try:
            with httpx.Client(timeout=httpx.Timeout(timeout, connect=min(5, timeout)), trust_env=False) as client:
                response = client.post(base_url + endpoint, **data)
                response.raise_for_status()
                payload = response.json()
        except httpx.TimeoutException as error:
            raise DocumentControlError("Le service de contrôle a dépassé le délai de réponse.", status_code=504) from error
        except httpx.TransportError as error:
            raise DocumentControlError("Le service de contrôle est indisponible.", status_code=503) from error
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            if (accounting_endpoint or endpoint == "/extract-document") and status in (422, 502, 503, 504):
                try:
                    error_body = error.response.json()
                    detail = error_body.get("detail") if isinstance(error_body, dict) else None
                except ValueError:
                    detail = None
                if isinstance(detail, str) and detail:
                    raise DocumentControlError(detail, status_code=status) from error
            message = {
                413: "Le document dépasse la taille ou le nombre de pages autorisé.",
                415: "Le service de contrôle ne prend pas en charge ce format.",
                422: "Le document est illisible, endommagé ou dépasse les limites de lecture.",
            }.get(status)
            if message:
                raise DocumentControlError(message, status_code=status) from error
            raise DocumentControlError("Le service de contrôle n’a pas pu traiter le document.", status_code=502) from error
        except ValueError as error:
            raise DocumentControlError("Le service de contrôle a renvoyé un résultat illisible.", status_code=502) from error
        if not isinstance(payload, dict):
            raise DocumentControlError("Le service de contrôle a renvoyé un résultat illisible.", status_code=502)
        return payload

    @staticmethod
    def _object_list(payload: dict, key: str) -> list[dict]:
        value = payload.get(key)
        if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
            raise DocumentControlError("Le service de contrôle a renvoyé des données illisibles.")
        return value


def evaluate_invoice(fields: Mapping, read_issues: Sequence[str] = ()) -> tuple[str, dict]:
    values = {field: decimal_string(fields.get(field)) for field in INVOICE_FIELDS}
    ht, rate, vat, ttc = (Decimal(values[field]) if values[field] is not None else None for field in INVOICE_FIELDS)
    problems = list(read_issues)
    discrepancies = []
    expected_vat = expected_ttc = None
    if rate is not None and not 0 <= rate <= 100:
        problems.append("Le taux de TVA doit être compris entre 0 et 100 %.")
        rate = None
    if ht is None or ttc is None or (rate is None and vat is None):
        problems.append("Confirmez le total HT, le total TTC et le taux ou le montant de TVA.")
    if ht is not None and rate is not None:
        expected_vat = (ht * rate / Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if expected_vat == 0:
            expected_vat = abs(expected_vat)
        if vat is not None and vat != expected_vat:
            discrepancies.append("Le montant de TVA déclaré diffère du montant calculé à partir du taux.")
    tax = expected_vat if expected_vat is not None else vat
    if ht is not None and tax is not None:
        expected_ttc = ht + tax
        if ttc is not None and ttc != expected_ttc:
            discrepancies.append("Le total TTC déclaré diffère de la somme du HT et de la TVA.")
    status = "A_CONTROLER" if problems else "BLOQUE" if discrepancies else "CONFORME"
    return status, {
        "fields": values,
        "expected_vat": format(expected_vat, ".2f") if expected_vat is not None else None,
        "expected_ttc": format(expected_ttc, ".6f") if expected_ttc is not None else None,
        "issues": list(dict.fromkeys(problems + discrepancies)),
    }


def statement_total(record: Decompte) -> str | None:
    declared = {}
    for total in record.totals or ():
        page = total.get("page")
        if page in declared:
            return None
        declared[page] = clean_input_decimal(total.get("amount_ht"))
    if declared.get(None) is not None:
        return declared[None]

    pages = {line.get("page") for line in record.lines or ()}
    if pages and None not in pages and declared.keys() - {None} == pages:
        amounts = [declared[page] for page in pages]
        if all(amount is not None for amount in amounts):
            return format(sum(map(Decimal, amounts)), "f")
    return None


def invoice_statement_comparison(record: Decompte, invoice: DecompteInvoice | None) -> dict:
    invoice_fields = (invoice.results or {}).get("fields", {}) if invoice else {}
    invoice_ht = clean_input_decimal(invoice_fields.get("amount_ht"))
    statement_ht = statement_total(record)
    difference = None
    status = "EN_ATTENTE"
    if invoice_ht is not None and statement_ht is not None:
        difference = Decimal(invoice_ht) - Decimal(statement_ht)
        if invoice.status == "CONFORME" and record.status in (*VALIDATABLE_STATUSES, "VALIDE"):
            status = "BLOQUE" if abs(difference) > HT_TOLERANCE else "CONFORME"
        else:
            status = "A_CONTROLER"
    return {
        "invoice_ht": invoice_ht, "statement_ht": statement_ht, "status": status,
        "difference": format(difference, "f") if difference is not None else None,
        "tolerance": format(HT_TOLERANCE, "f"),
    }


def scan_confirmation_issue(issue: object) -> bool:
    if not isinstance(issue, Mapping) or issue.get("rule") != "RM-07":
        return False
    evidence = issue.get("evidence")
    return isinstance(evidence, Mapping) and evidence.get("ocr") in ("GLM-OCR", "Tesseract")


def statement_identity(record: Decompte) -> str:
    return f"{record.id}:{record.created_at.isoformat()}"


def erase_statement_records(db: Session, statement_ids: Sequence[int]) -> set[str]:
    if not statement_ids:
        return set()
    statements = Decompte.id.in_(statement_ids)
    invoices = DecompteInvoice.decompte_id.in_(statement_ids)
    originals = set(db.scalars(select(Decompte.file_path).where(statements)))
    originals.update(db.scalars(select(DecompteInvoice.file_path).where(invoices)))
    invoice_ids = select(DecompteInvoice.id).where(invoices)
    db.execute(delete(PythonJob).where(or_(
        and_(PythonJob.kind == "extract_decompte", PythonJob.record_id.in_(statement_ids)),
        and_(PythonJob.kind == "extract_invoice", PythonJob.record_id.in_(invoice_ids)),
    )).execution_options(synchronize_session=False))
    db.execute(delete(DecompteEvent).where(DecompteEvent.decompte_id.in_(statement_ids)))
    db.execute(delete(DecompteInvoice).where(invoices))
    db.execute(delete(Decompte).where(statements))
    return originals


def erase_statement_originals(db: Session, store: FileStore, originals: set[str]) -> int:
    failures = 0
    for path in originals:
        if not path.startswith(("decomptes/", "factures/")):
            failures += 1
            continue
        if any(db.scalar(select(model.id).where(column == path).limit(1)) is not None for model, column in (
            (Decompte, Decompte.file_path), (DecompteInvoice, DecompteInvoice.file_path),
            (MarcheVersion, MarcheVersion.source_file_path),
        )):
            continue
        try:
            store.delete(path)
        except (FileError, OSError):
            failures += 1
    return failures


@contextmanager
def transaction(db: Session):
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


class Workflow:
    def __init__(self, db: Session, store: FileStore, control: DocumentControl | None = None):
        self.db = db
        self.store = store
        self.control = control or DocumentControl(store)

    def deposit_batch(self, user: User, market_id: int, documents: Sequence[Deposit]) -> list[Decompte]:
        files = [entry for item in documents for entry in (item.file, item.invoice) if entry is not None]
        try:
            if not 1 <= len(documents) <= 5:
                raise WorkflowError("Le lot doit comporter entre 1 et 5 décomptes.", "documents")
            if sum(item.size for item in files) > MAX_BATCH_SIZE:
                raise WorkflowError("Le lot doit peser au maximum 100 Mio, factures comprises.", "documents")
            with transaction(self.db):
                self._authorize(user, market_id, allowed=user.can_deposit)
                market = self._lock_market(market_id)
                records = []
                for index, item in enumerate(documents):
                    records.append(self._deposit(user, market, item, index))
                return records
        except BaseException:
            for file in files:
                self.store.delete(file.path)
            raise

    def _deposit(self, user: User, market: Marche, item: Deposit, index: int) -> Decompte:
        field = f"documents.{index}.period"
        period = item.period.strip() if isinstance(item.period, str) else ""
        if not PERIOD_PATTERN.fullmatch(period):
            raise WorkflowError("Saisissez une période au format AAAA-MM.", field)
        day = date.fromisoformat(period + "-01")
        if market.starts_on is not None and period == market.starts_on.strftime("%Y-%m"):
            day = market.starts_on
        if market.starts_on is not None and period < market.starts_on.strftime("%Y-%m"):
            raise WorkflowError("Aucun bordereau ne s’applique à cette période.", field)
        version = self.db.scalar(
            select(MarcheVersion).where(
                MarcheVersion.marche_id == market.id, MarcheVersion.effective_on <= day,
            ).order_by(MarcheVersion.effective_on.desc(), MarcheVersion.number.desc()).limit(1)
        )
        if version is None:
            raise WorkflowError("Aucun bordereau ne s’applique à cette période.", field)
        prior = self.db.scalar(select(func.max(Decompte.version)).where(
            Decompte.marche_id == market.id, Decompte.period == period,
        )) or 0
        record = Decompte(
            marche_id=market.id, marche_version_id=version.id, period=period,
            version=prior + 1, status="EXTRACTION_EN_COURS", extraction_attempt=1,
            file_name=item.file.name, file_path=item.file.path, sha256=item.file.sha256,
            lines=[], issues=[], anomalies=[],
        )
        self.db.add(record)
        self.db.flush()
        self._event(record, "DEPOT", user, details={"sha256": record.sha256, "marche_version_id": version.id})
        self._queue("extract_decompte", record.id, record.extraction_attempt)
        if item.invoice is not None:
            self._record_invoice(record, user, item.invoice)
        return record

    def retry(self, user: User, decompte_id: int) -> None:
        with transaction(self.db):
            record = self._editable_record(user, decompte_id, allowed=user.can_deposit)
            if record.status not in RETRY_STATUSES:
                raise WorkflowError("Cette version n’attend pas une nouvelle extraction.", "file")
            record.status = "EXTRACTION_EN_COURS"
            record.extraction_attempt += 1
            self._event(record, "RELANCE_EXTRACTION", user)
            self._queue("extract_decompte", record.id, record.extraction_attempt)

    def attach_invoice(self, user: User, decompte_id: int, stored: StoredFile) -> DecompteInvoice:
        try:
            with transaction(self.db):
                record = self._lock_record(decompte_id)
                self._authorize(user, record.marche_id, allowed=user.can_deposit)
                if not self.can_attach_invoice(record):
                    raise WorkflowError("Cette version ne peut plus recevoir de facture.", "invoice")
                return self._record_invoice(record, user, stored)
        except BaseException:
            self.store.delete(stored.path)
            raise

    def current_invoice(self, decompte_id: int) -> DecompteInvoice | None:
        return self.db.scalar(select(DecompteInvoice).where(
            DecompteInvoice.decompte_id == decompte_id,
        ).order_by(DecompteInvoice.id.desc()).limit(1).execution_options(populate_existing=True))

    def review_invoice(self, user: User, decompte_id: int, invoice_id: int, fields: Mapping) -> None:
        with transaction(self.db):
            record = self._editable_record(user, decompte_id, allowed=user.can_review)
            invoice = self.current_invoice(record.id)
            if invoice is None or invoice.id != invoice_id or invoice.status != "A_CONTROLER":
                raise WorkflowError("Actualisez le dossier avant de vérifier cette facture.", "invoice_id")
            cleaned = {field: clean_input_decimal(fields.get(field)) for field in INVOICE_FIELDS}
            for field, value in cleaned.items():
                supplied = fields.get(field)
                if supplied not in ("", None) and value is None:
                    raise WorkflowError("Saisissez un montant décimal valide.", field)
            status, results = evaluate_invoice(cleaned)
            if status == "A_CONTROLER":
                raise WorkflowError(results["issues"][0], "invoice")
            previous = invoice.results
            invoice.status, invoice.results = status, results
            self._event(record, "FACTURE_REVUE", user, details={
                "invoice_id": invoice.id, "previous": previous, "status": status, "results": results,
            })

    def confirm_extraction(self, user: User, decompte_id: int) -> None:
        with transaction(self.db):
            record = self._editable_record(user, decompte_id, allowed=user.can_review)
            issues = record.issues or []
            remaining = [issue for issue in issues if not scan_confirmation_issue(issue)]
            if not record.lines or len(remaining) == len(issues):
                raise WorkflowError("Aucune lecture OCR ne peut être confirmée pour ce dossier.", "lines")
            self._event(record, "LECTURE_CONFIRMEE", user, details={"previous_issues": issues})
            record.issues = remaining
            self._run_checks(record, user)

    def recheck(self, user: User, decompte_id: int) -> None:
        with transaction(self.db):
            record = self._editable_record(user, decompte_id, allowed=user.can_review)
            if not record.lines:
                raise WorkflowError("Déposez un décompte lisible avant de relancer les contrôles.", "lines")
            self._run_checks(record, user)

    def decide(
        self, user: User, decompte_id: int, decision: str, justification: str | None = None,
    ) -> None:
        refusal = None
        with transaction(self.db):
            record = self._lock_record(decompte_id)
            self._authorize(user, record.marche_id)
            if not user.can_review:
                self._event(record, "DECISION_INTERDITE", user)
                refusal = WorkflowError("Vous n’êtes pas habilité à prendre cette décision.", status_code=403)
            else:
                self._assert_editable(record)
                refusal = self._decide(record, user, decision, justification)
        if refusal is not None:
            raise refusal

    def delete_statement(self, user: User, decompte_id: int, expected_identity: str) -> bool:
        recheck_required = False
        with transaction(self.db):
            record = self._lock_record(decompte_id)
            self._authorize(user, record.marche_id, allowed=user.can_review)
            if expected_identity != statement_identity(record):
                raise WorkflowError("Le formulaire a expiré. Vérifiez le dossier avant de renouveler l’action.",
                                    "deletion", 409)
            if record.status == Decompte.VALIDE and record.superseded_at is None:
                later = self.db.scalars(self._active_history(record).where(Decompte.period > record.period)).all()
                recheck_required = bool(later)
                for other in later:
                    other.status, other.validated_at = Decompte.A_CONTROLER, None
                    self._event(other, "REFERENCE_SUPPRIMEE", user, details={"period": record.period})
            originals = erase_statement_records(self.db, [record.id])
        if erase_statement_originals(self.db, self.store, originals):
            logger.warning("Certains originaux du décompte supprimé %s n’ont pas pu être retirés.", decompte_id)
        return recheck_required

    def _decide(
        self, record: Decompte, user: User, decision: str, justification: str | None,
    ) -> WorkflowError | None:
        reason = justification.strip() if justification else None
        if decision not in ("valider", "rejeter", "corriger"):
            raise WorkflowError("La décision n’est pas reconnue.")
        if (decision != "valider" and not reason) or (reason and len(reason) > 2000):
            raise WorkflowError("Saisissez une justification de 1 à 2 000 caractères.", "justification")
        if decision != "valider":
            record.status = "REJETE" if decision == "rejeter" else "A_CORRIGER"
            self._event(record, "REJET" if decision == "rejeter" else "DEMANDE_CORRECTION", user, reason)
            if decision == "rejeter":
                self._check_successor(record, reference_removed=True)
            return None
        if record.status not in VALIDATABLE_STATUSES:
            return WorkflowError("Le décompte doit être contrôlé et les erreurs bloquantes corrigées avant validation.")
        previous = self._previous_statement(record)
        if previous is not None and previous.status != Decompte.VALIDE:
            return WorkflowError("Validez le décompte précédent avant de valider cette période.")
        invoice = self.current_invoice(record.id)
        if invoice is None:
            return WorkflowError("Joignez la facture du décompte avant validation.")
        if invoice.status != "CONFORME":
            return WorkflowError("La facture jointe doit être contrôlée et conforme avant validation.")
        if self.db.scalar(self._active_history(record).where(Decompte.period > record.period).limit(1)) is not None:
            return WorkflowError("Une période ultérieure est déjà validée. Cette validation modifierait son historique de référence.")
        self._run_checks(record, user)
        if record.status not in VALIDATABLE_STATUSES:
            return WorkflowError("Le recontrôle a détecté un écart à corriger avant validation.")
        comparison = invoice_statement_comparison(record, invoice)
        if comparison["status"] == "BLOQUE":
            return WorkflowError("L’écart entre le total HT de la facture et le total HT vérifié du décompte dépasse 100 DH.")
        if comparison["status"] != "CONFORME":
            return WorkflowError("Confirmez le total HT du décompte pour le rapprocher de la facture.")
        if record.status == "EN_ALERTE" and not reason:
            return WorkflowError("Une alerte exige une justification.", "justification")
        now = utcnow()
        for predecessor in self.db.scalars(self._active_history(record).where(Decompte.period == record.period)):
            predecessor.superseded_at = now
        record.status, record.validated_at = "VALIDE", now
        self._event(record, "VALIDATION", user, reason)
        self._check_successor(record)
        return None

    def can_edit(self, record: Decompte) -> bool:
        return record.status not in FINAL_STATUSES and self._is_latest_version(record)

    def can_attach_invoice(self, record: Decompte) -> bool:
        return record.status not in CLOSED_STATUSES and self._is_latest_version(record)

    def _is_latest_version(self, record: Decompte) -> bool:
        return self.db.scalar(select(Decompte.id).where(
            Decompte.marche_id == record.marche_id,
            Decompte.period == record.period,
            Decompte.version > record.version,
        ).limit(1)) is None

    def store_extraction(self, decompte_id: int, attempt: int, extraction: dict | None) -> None:
        record = self._lock_record(decompte_id)
        if not is_current_attempt(record, attempt):
            return
        if extraction is None:
            record.status = "EXTRACTION_ECHOUEE"
            self._event(record, "ECHEC_EXTRACTION")
            return
        record.lines, record.issues, record.anomalies = extraction["lines"], extraction["issues"], []
        record.totals = extraction.get("totals", [])
        record.status = "A_CONTROLER"
        self._event(record, "EXTRACTION", details={"lines": record.lines, "issues": record.issues, "totals": record.totals})
        if record.lines:
            self._check_readings(record)
            self._check_successor(record)

    def store_invoice_extraction(self, invoice_id: int, extraction: dict | None) -> None:
        invoice = self.db.get(DecompteInvoice, invoice_id)
        if invoice is None:
            return
        record = self._lock_record(invoice.decompte_id)
        if was_withdrawn(self.db, record.id):
            return
        self.db.refresh(invoice)
        if invoice.status != "EN_ATTENTE":
            return
        extraction = extraction or {"fields": {}, "issues": [INVOICE_FAILURE]}
        invoice.status, invoice.results = evaluate_invoice(extraction["fields"], extraction["issues"])
        self._event(record, "FACTURE_CONTROLE", details={
            "invoice_id": invoice.id, "status": invoice.status, "results": invoice.results,
        })

    def _check_successor(self, record: Decompte, *, reference_removed: bool = False) -> None:
        """Only the next period uses this cumulative quantity, regardless of OCR completion order."""
        following = self.db.scalar(self._history_candidates(record).where(
            Decompte.period > record.period,
        ).order_by(Decompte.period, Decompte.version.desc()).limit(1))
        if (following is None or not following.lines or following.status in FINAL_STATUSES
                or following.status == Decompte.EXTRACTION_ECHOUEE or not self._is_latest_version(following)):
            return
        reference = self.previous_statement_reference(following)
        if reference_removed and reference.get("id") != record.id:
            return
        if reference["known"] and not reference["stale"] and not reference.get("pending"):
            return
        previous = self._previous_statement(following)
        if previous is None or (not reference_removed and previous.id != record.id):
            return
        if following.status == Decompte.A_CORRIGER and self.db.scalar(select(DecompteEvent.action).where(
            DecompteEvent.decompte_id == following.id, DecompteEvent.action.in_(("CONTROLE", "DEMANDE_CORRECTION")),
        ).order_by(DecompteEvent.id.desc()).limit(1)) == "DEMANDE_CORRECTION":
            return
        self._check_readings(following)

    def _check_readings(self, record: Decompte) -> None:
        try:
            self._run_checks(record)
        except DocumentControlError:
            # Persist OCR independently of the availability of the checks API.
            record.status, record.anomalies = Decompte.A_CONTROLER, []
            self._event(record, "CONTROLE_A_RELANCER")
            logger.warning("Contrôle du décompte %s à relancer.", record.id)

    def _run_checks(self, record: Decompte, user: User | None = None) -> None:
        previous = self._previous_statement(record)
        reference = None
        if previous is not None:
            reference = {"id": previous.id, "period": previous.period, "version": previous.version,
                         "attempt": previous.extraction_attempt}
            if not previous.lines or previous.status in (Decompte.EXTRACTION_EN_COURS, Decompte.EXTRACTION_ECHOUEE):
                record.status, record.anomalies = Decompte.A_CONTROLER, []
                self._event(record, "CONTROLE_EN_ATTENTE", user, details={"previous_statement": reference})
                return
        contract = [
            {
                "code": line.code, "unit": line.unit or None, "unit_price": format(line.unit_price, "f"),
                "quantity": format(line.quantity, "f") if line.quantity is not None else None,
            }
            for line in self.db.scalars(select(MarcheLine).where(
                MarcheLine.marche_version_id == record.marche_version_id,
            ).order_by(MarcheLine.id))
        ]
        previous_statement = None
        if previous is not None:
            previous_statement = {
                "source": f"Décompte #{previous.id} · {previous.period} · v{previous.version}",
                "lines": [
                    {
                        "code": line["code"],
                        "cumulative_quantity": clean_input_decimal(line.get("cumulative_quantity")),
                        "unit_price": clean_input_decimal(line.get("unit_price")),
                    }
                    for line in previous.lines or ()
                    if isinstance(line, dict) and isinstance(line.get("code"), str) and line["code"].strip()
                ],
            }
        record.anomalies = self.control.check(record.lines or [], contract, previous_statement, record.totals or [])
        severities = {anomaly["severity"] for anomaly in record.anomalies}
        if "BLOCAGE" in severities:
            record.status = "BLOQUE"
        elif record.issues or "REVUE" in severities:
            record.status = "A_CONTROLER"
        elif severities.intersection(("ERREUR", "ECART")):
            record.status = "A_CORRIGER"
        elif "ALERTE" in severities:
            record.status = "EN_ALERTE"
        else:
            record.status = "CONFORME"
        self._event(record, "CONTROLE", user, details={
            "marche_version_id": record.marche_version_id, "status": record.status, "anomalies": record.anomalies,
            "totals": record.totals, "previous_statement": reference,
        })

    def previous_statement_reference(self, record: Decompte) -> dict:
        event = self.db.execute(select(DecompteEvent.action, DecompteEvent.details).where(
            DecompteEvent.decompte_id == record.id,
            DecompteEvent.action.in_(("CONTROLE", "CONTROLE_EN_ATTENTE", "CONTROLE_A_RELANCER")),
        ).order_by(DecompteEvent.id.desc()).limit(1)).first()
        if event and event.action == "CONTROLE_A_RELANCER":
            return {"known": False, "stale": False, "retry": True}
        if not event or not isinstance(event.details, dict) or "previous_statement" not in event.details:
            return {"known": False, "stale": False}
        reference = dict(event.details["previous_statement"] or {})
        attempt = reference.pop("attempt", None)
        current = self._previous_statement(record) if record.status not in FINAL_STATUSES else None
        stale = record.status not in FINAL_STATUSES and (
            reference.get("id") != (current.id if current else None)
            or (current is not None and attempt is not None and attempt != current.extraction_attempt)
        )
        if current is not None and current.status != Decompte.VALIDE:
            reference["provisional"] = True
        if event.action == "CONTROLE_EN_ATTENTE":
            reference["pending"] = True
            if current is not None and not stale:
                reference["reading"] = current.status == Decompte.EXTRACTION_EN_COURS
                reference["unreadable"] = not reference["reading"] and not current.lines
        return {**reference, "known": True, "stale": stale}

    def _previous_statement(self, record: Decompte) -> Decompte | None:
        return self.db.scalar(self._history_candidates(record).where(
            Decompte.period < record.period,
        ).order_by(
            Decompte.period.desc(), case((Decompte.status == Decompte.VALIDE, 0), else_=1),
            Decompte.version.desc(),
        ).limit(1))

    def _history_candidates(self, record: Decompte):
        return select(Decompte).where(
            Decompte.marche_id == record.marche_id, Decompte.superseded_at.is_(None),
            Decompte.status != Decompte.REJETE,
            ~Decompte.events.any(DecompteEvent.action == "RETRAIT"),
        ).execution_options(populate_existing=True)

    def _active_history(self, record: Decompte):
        return select(Decompte).where(
            Decompte.marche_id == record.marche_id, Decompte.status == "VALIDE", Decompte.superseded_at.is_(None),
        )

    def _record_invoice(self, record: Decompte, user: User, file: StoredFile) -> DecompteInvoice:
        invoice = DecompteInvoice(
            decompte_id=record.id, file_name=file.name, file_path=file.path, sha256=file.sha256, status="EN_ATTENTE",
        )
        self.db.add(invoice)
        self.db.flush()
        self._event(record, "FACTURE_DEPOT", user, details={
            "invoice_id": invoice.id, "name": invoice.file_name, "sha256": invoice.sha256,
        })
        self._queue("extract_invoice", invoice.id)
        return invoice

    def _queue(self, kind: str, record_id: int, attempt: int = 1) -> None:
        self.db.add(PythonJob(kind=kind, record_id=record_id, attempt=attempt, status="pending", available_at=utcnow()))

    def _editable_record(self, user: User, decompte_id: int, *, allowed: bool) -> Decompte:
        record = self._lock_record(decompte_id)
        self._authorize(user, record.marche_id, allowed=allowed)
        self._assert_editable(record)
        return record

    def _assert_editable(self, record: Decompte) -> None:
        if not self.can_edit(record):
            raise WorkflowError("Cette version ne peut plus être modifiée.")

    def _authorize(self, user: User, market_id: int, *, allowed: bool = True) -> None:
        if not can_access_market(self.db, user, market_id):
            raise WorkflowError("Le marché demandé est introuvable.", status_code=404)
        if not allowed:
            raise WorkflowError("Vous n’êtes pas habilité à effectuer cette action.", status_code=403)

    def _lock_record(self, decompte_id: int) -> Decompte:
        market_id = self.db.scalar(select(Decompte.marche_id).where(Decompte.id == decompte_id))
        if market_id is None:
            raise WorkflowError("Le décompte demandé est introuvable.", status_code=404)
        self._lock_market(market_id)
        record = self.db.get(Decompte, decompte_id, populate_existing=True)
        if record is None:
            raise WorkflowError("Le décompte demandé est introuvable.", status_code=404)
        return record

    def _lock_market(self, market_id: int) -> Marche:
        market = lock_market(self.db, market_id)
        if market is None:
            raise WorkflowError("Le marché demandé est introuvable.", status_code=404)
        return market

    def _event(
        self, record: Decompte, action: str, user: User | None = None,
        justification: str | None = None, details: dict | None = None,
    ) -> None:
        self.db.add(DecompteEvent(
            decompte_id=record.id, actor_id=user.id if user is not None else None,
            actor_name=user.name if user is not None else None,
            action=action, justification=justification, details=details, created_at=utcnow(),
        ))


def is_current_attempt(record: Decompte, attempt: int) -> bool:
    return record.status == "EXTRACTION_EN_COURS" and record.extraction_attempt == attempt


def was_withdrawn(db: Session, decompte_id: int) -> bool:
    return db.scalar(select(DecompteEvent.id).where(
        DecompteEvent.decompte_id == decompte_id, DecompteEvent.action == "RETRAIT",
    ).limit(1)) is not None
