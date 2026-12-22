from __future__ import annotations

import logging
import os
import signal
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
from threading import Event
from uuid import uuid4

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from .db import Decompte, DecompteInvoice, PythonJob, SessionLocal, lock_market, utcnow
from .utils.files import FileStore
from .services.workflow import (
    STATEMENT_EXTRACTION_TIMEOUT, DocumentControl, DocumentControlError, Workflow, WorkflowError,
    is_current_attempt, transaction, was_withdrawn,
)


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ClaimedJob:
    id: int
    kind: str
    record_id: int
    attempt: int
    token: str


def claim_job(db: Session, lease_seconds: float, now: datetime | None = None) -> ClaimedJob | None:
    now = now or utcnow()
    cutoff = now - timedelta(seconds=lease_seconds)
    eligible = or_(
        and_(PythonJob.status == "pending", PythonJob.available_at <= now),
        and_(PythonJob.status == "running", PythonJob.claimed_at <= cutoff),
    )
    with transaction(db):
        row = db.execute(
            select(PythonJob.id, PythonJob.kind, PythonJob.record_id, PythonJob.attempt)
            # Reserve the next job during the short claim transaction only.
            .with_hint(PythonJob, "WITH (UPDLOCK, READPAST, READCOMMITTEDLOCK)", dialect_name="mssql")
            .where(eligible).order_by(PythonJob.available_at, PythonJob.id).limit(1)
        ).first()
        if row is None:
            return None
        token = str(uuid4())
        result = db.execute(update(PythonJob).where(PythonJob.id == row.id, eligible).values(
            status="running", claimed_at=now, lease_token=token,
        ).execution_options(synchronize_session=False))
        if result.rowcount != 1:
            return None
        return ClaimedJob(row.id, row.kind, row.record_id, row.attempt, token)


def queued_file(db: Session, job: ClaimedJob) -> tuple[str, str, str] | None:
    if job.kind == "extract_decompte":
        record = db.get(Decompte, job.record_id)
        if record is None or not is_current_attempt(record, job.attempt):
            return None
    else:
        record = db.get(DecompteInvoice, job.record_id)
        if record is None or record.status != "EN_ATTENTE" or was_withdrawn(db, record.decompte_id):
            return None
    return record.file_name, record.file_path, record.sha256


def finish_job(
    db: Session, workflow: Workflow, job: ClaimedJob, result: dict | None,
    error: str | None = None, apply: bool = True,
) -> bool:
    with transaction(db):
        if apply:
            market = select(Decompte.marche_id)
            if job.kind == "extract_invoice":
                market = market.join(DecompteInvoice).where(DecompteInvoice.id == job.record_id)
            else:
                market = market.where(Decompte.id == job.record_id)
            market_id = db.scalar(market)
            if market_id is None or lock_market(db, market_id) is None:
                apply = False
        updated = db.execute(update(PythonJob).where(
            PythonJob.id == job.id, PythonJob.status == "running", PythonJob.lease_token == job.token,
        ).values(
            status="failed" if error else "done", claimed_at=None, lease_token=None, last_error=error,
        ).execution_options(synchronize_session=False))
        if updated.rowcount != 1:
            return False
        if apply:
            try:
                if job.kind == "extract_decompte":
                    workflow.store_extraction(job.record_id, job.attempt, result)
                else:
                    workflow.store_invoice_extraction(job.record_id, result)
            except WorkflowError as exc:
                if exc.status_code != 404:
                    raise
        return True


def process_one(session_factory, store: FileStore, control: DocumentControl | None = None) -> bool:
    control = control or DocumentControl(store)
    lease = max(control.extraction_timeout, STATEMENT_EXTRACTION_TIMEOUT) + 60
    with session_factory() as db:
        job = claim_job(db, lease)
        if job is None:
            return False
        if job.kind not in ("extract_decompte", "extract_invoice"):
            finish_job(db, Workflow(db, store, control), job, None, "Type de traitement inconnu.", apply=False)
            return True
        document = queued_file(db, job)

    # The worker holds no database locks while it reads and sends the original document.
    payload = None
    error_message = None
    if document is not None:
        try:
            extract = control.extract if job.kind == "extract_decompte" else control.extract_invoice
            payload = extract(*document)
        except DocumentControlError as error:
            error_message = str(error)

    with session_factory() as db:
        workflow = Workflow(db, store, control)
        finish_job(db, workflow, job, payload, error_message, apply=document is not None)
    logger.info("Traitement %s terminé.", job.id)
    return True


def consume(store: FileStore, stop: Event) -> None:
    control = DocumentControl(store)
    while not stop.is_set():
        try:
            if process_one(SessionLocal, store, control):
                continue
        except Exception as error:
            logger.error("Le traitement reprendra après une erreur %s.", type(error).__name__)
        stop.wait(1)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    store = FileStore(os.environ.get("STORAGE_ROOT", "/app/storage/app/private"))
    stop = Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    concurrency = max(1, min(5, int(os.environ.get("CONTROLE_WORKERS", "2"))))
    logger.info("Traitements de documents simultanés : %d.", concurrency)
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        tasks = [pool.submit(consume, store, stop) for _ in range(concurrency)]
        for task in tasks:
            task.result()


if __name__ == "__main__":
    main()
