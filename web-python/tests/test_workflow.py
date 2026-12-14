import hashlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO
from threading import Event
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.db import (
    Decompte, DecompteEvent, Marche, MarcheLine, MarcheVersion, PythonJob, User, build_engine, create_schema, utcnow,
)
from app.files import FileStore
from app.worker import claim_job, finish_job, process_one
from app.workflow import Deposit, DocumentControl, DocumentControlError, Workflow, WorkflowError, evaluate_invoice


LINE = {
    "code": "A102", "designation": "Béton", "unit": "m²", "quantity": "45",
    "previous_quantity": "0", "month_quantity": "40", "cumulative_quantity": "40",
    "unit_price": "250", "amount": "10000",
}
INVOICE = {"amount_ht": "100.025", "vat_rate": "20", "vat_amount": "20.01", "amount_ttc": "120.035"}


class FixtureControl:
    extraction_timeout = 1

    def __init__(self):
        self.previous_statements = []
        self.fail_extract = False

    def extract(self, *document):
        if self.fail_extract:
            raise DocumentControlError("Source indisponible.")
        return {"lines": [LINE.copy()], "issues": []}

    def extract_invoice(self, *document):
        return {"fields": INVOICE.copy(), "issues": ["Vérifiez le scan."]}

    def check(self, lines, contract, previous_statement, totals):
        self.previous_statements.append(previous_statement)
        assert contract == [{"code": "A102", "unit": "m²", "unit_price": "250.000000", "quantity": "45.000000"}]
        previous_lines = previous_statement["lines"] if previous_statement else []
        previous_total = next((item["cumulative_quantity"] for item in previous_lines if item["code"] == lines[0]["code"]), "0")
        expected = Decimal(previous_total)
        if Decimal(lines[0]["previous_quantity"]) != expected:
            return [{"severity": "ALERTE", "rule": "RM-04", "expected": str(expected)}]
        return []


@pytest.fixture
def workflow_state(tmp_path):
    engine = build_engine(f"sqlite+pysqlite:///{(tmp_path / 'workflow.sqlite').as_posix()}")
    create_schema(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    files = FileStore(tmp_path / "private")
    with factory() as db:
        direction = User(name="Direction", email="d@example.test", password="-", role="direction")
        bureau = User(name="Bureau", email="b@example.test", password="-", role="bureau_ordre")
        market = Marche(reference="M-001", name="Marché fictif", starts_on=date(2025, 1, 15), users=[direction, bureau])
        version = MarcheVersion(marche=market, number=1, effective_on=date(2025, 1, 15))
        version.lines.append(MarcheLine(
            code="A102", designation="Béton", unit="m²", quantity=Decimal("45"), unit_price=Decimal("250"),
        ))
        db.add(version)
        db.commit()
        direction_id, bureau_id, market_id = direction.id, bureau.id, market.id
    try:
        yield factory, files, direction_id, bureau_id, market_id
    finally:
        engine.dispose()


def store(files, name="statement.pdf", directory="decomptes"):
    return files.save(SimpleNamespace(filename=name, file=BytesIO(b"%PDF-1.4\nfixture")), directory)


def ready_extraction(service, bureau, record, line, files):
    amount = line["amount"]
    service.store_extraction(record.id, 1, {
        "lines": [line], "issues": [], "totals": [{"page": None, "amount_ht": amount}],
    })
    service.db.commit()
    invoice = service.attach_invoice(bureau, record.id, store(files, "invoice.pdf", "factures"))
    service.store_invoice_extraction(invoice.id, {
        "fields": {"amount_ht": amount, "vat_rate": "0", "vat_amount": "0", "amount_ttc": amount}, "issues": [],
    })
    service.db.commit()


def test_batch_rollback_removes_files_and_never_publishes_jobs(workflow_state):
    factory, files, _, bureau, market_id = workflow_state
    first, second = store(files), store(files)
    with factory() as db:
        with pytest.raises(WorkflowError) as result:
            Workflow(db, files).deposit_batch(db.get(User, bureau), market_id, [
                Deposit("2025-01", first), Deposit("2024-12", second),
            ])
        assert result.value.field == "documents.1.period"
        assert db.scalars(select(Decompte)).all() == []
        assert db.scalars(select(PythonJob)).all() == []
    assert not files.open_path(first.path).exists()
    assert not files.open_path(second.path).exists()


def test_invoices_and_denied_decisions_gate_the_statement(workflow_state):
    factory, files, direction_id, bureau_id, market_id = workflow_state
    control = FixtureControl()
    with factory() as db:
        bureau, direction = db.get(User, bureau_id), db.get(User, direction_id)
        service = Workflow(db, files, control)
        record, = service.deposit_batch(bureau, market_id, [Deposit("2025-01", store(files))])
        identifier = record.id
        assert record.status == "EXTRACTION_EN_COURS"
        assert service.current_invoice(identifier) is None
        with pytest.raises(WorkflowError) as denied:
            service.decide(direction, identifier, "valider")
        assert denied.value.status_code == 403
        assert db.scalar(select(DecompteEvent).where(DecompteEvent.action == "DECISION_INTERDITE")).actor_id == direction_id
    assert process_one(factory, files, control)
    with factory() as db:
        service = Workflow(db, files, control)
        bureau = db.get(User, bureau_id)
        with pytest.raises(WorkflowError, match="Joignez la facture"):
            service.decide(bureau, identifier, "valider")
        invoice = service.attach_invoice(bureau, identifier, store(files, "invoice.pdf", "factures"))
        assert invoice.status == "EN_ATTENTE"
    assert process_one(factory, files, control)
    assert not process_one(factory, files, control)
    with factory() as db:
        service = Workflow(db, files, control)
        bureau = db.get(User, bureau_id)
        invoice = service.current_invoice(identifier)
        assert invoice.status == "A_CONTROLER"
        assert invoice.results["expected_vat"] == "20.01"
        with pytest.raises(WorkflowError, match="La facture"):
            service.decide(bureau, identifier, "valider")
        service.review_invoice(bureau, identifier, invoice.id, INVOICE)
        assert invoice.status == "CONFORME"
        record = db.get(Decompte, identifier)
        record.totals = [{"page": None, "amount_ht": "10000"}]
        db.commit()
        with pytest.raises(WorkflowError, match="dépasse 100 DH"):
            service.decide(bureau, identifier, "valider")
        conforming = {"amount_ht": "10100", "vat_rate": "20", "vat_amount": "2020", "amount_ttc": "12120"}
        new_invoice = service.attach_invoice(bureau, identifier, store(files, "corrected.pdf", "factures"))
        service.store_invoice_extraction(new_invoice.id, {"fields": conforming, "issues": []})
        db.commit()
        service.decide(bureau, identifier, "valider")
        assert db.get(Decompte, identifier).status == "VALIDE"


def test_reprise_and_lease_keep_old_results_from_overwriting(workflow_state):
    factory, files, _, bureau_id, market_id = workflow_state
    control = FixtureControl()
    with factory() as db:
        service = Workflow(db, files, control)
        actor = db.get(User, bureau_id)
        record, = service.deposit_batch(actor, market_id, [Deposit("2025-01", store(files))])
        identifier = record.id
        first = claim_job(db, 10)
        assert claim_job(db, 10) is None
        replacement = claim_job(db, 10, utcnow() + timedelta(seconds=11))
        assert first.id == replacement.id and first.token != replacement.token
        assert not finish_job(db, service, first, {"lines": [LINE], "issues": []})
        assert db.get(Decompte, identifier, populate_existing=True).status == "EXTRACTION_EN_COURS"
        assert finish_job(db, service, replacement, None, "Service indisponible.")
        assert db.get(Decompte, identifier, populate_existing=True).status == "EXTRACTION_ECHOUEE"
        service.retry(actor, identifier)
        assert db.get(Decompte, identifier).extraction_attempt == 2
    assert process_one(factory, files, control)
    with factory() as db:
        assert db.get(Decompte, identifier).status == "CONFORME"
        assert [(job.attempt, job.status) for job in db.scalars(select(PythonJob).order_by(PythonJob.id))] == [
            (1, "failed"), (2, "done"),
        ]


def test_scan_shows_control_results_before_review_and_still_requires_confirmation(workflow_state):
    factory, files, _, bureau_id, market_id = workflow_state
    with factory() as db:
        bureau = db.get(User, bureau_id)
        service = Workflow(db, files, FixtureControl())
        record, = service.deposit_batch(bureau, market_id, [Deposit("2025-01", store(files))])
        line = {**LINE, "previous_quantity": "10", "cumulative_quantity": "50", "amount": "12500"}
        service.store_extraction(record.id, 1, {
            "lines": [line], "issues": [{"message": "Confirmez les valeurs lues par OCR."}],
        })
        db.commit()
        assert record.status == "A_CONTROLER"
        assert [anomaly["rule"] for anomaly in record.anomalies] == ["RM-04"]
        with pytest.raises(WorkflowError, match="doit être contrôlé"):
            service.decide(bureau, record.id, "valider", "Report confirmé.")
        service.correct_lines(bureau, record.id, [LINE])
        assert record.status == "CONFORME"


def test_previous_statement_uses_latest_active_version_and_rejects_retroactive_validation(workflow_state):
    factory, files, _, bureau_id, market_id = workflow_state
    control = FixtureControl()
    with factory() as db:
        service = Workflow(db, files, control)
        actor = db.get(User, bureau_id)
        first, = service.deposit_batch(actor, market_id, [Deposit("2025-01", store(files))])
        ready_extraction(service, actor, first, LINE, files)
        service.decide(actor, first.id, "valider")
        replacement, later = service.deposit_batch(actor, market_id, [
            Deposit("2025-01", store(files)), Deposit("2025-02", store(files)),
        ])
        replacement_line = {**LINE, "month_quantity": "75", "cumulative_quantity": "75", "amount": "18750"}
        later_line = {**LINE, "previous_quantity": "75", "cumulative_quantity": "115", "amount": "28750"}
        ready_extraction(service, actor, replacement, replacement_line, files)
        ready_extraction(service, actor, later, later_line, files)
        service.decide(actor, replacement.id, "valider")
        assert first.superseded_at is not None and replacement.superseded_at is None
        service.decide(actor, later.id, "valider")
        assert control.previous_statements[-1] == {
            "source": f"Décompte #{replacement.id} · 2025-01 · v2",
            "lines": [{"code": "A102", "cumulative_quantity": "75"}],
        }
        pending, third = service.deposit_batch(actor, market_id, [
            Deposit("2025-02", store(files)), Deposit("2025-03", store(files)),
        ])
        service.store_extraction(pending.id, 1, {"lines": [
            {**later_line, "month_quantity": "50", "cumulative_quantity": "125", "amount": "31250"},
        ], "issues": []})
        third_line = {**LINE, "previous_quantity": "115", "cumulative_quantity": "155", "amount": "38750"}
        ready_extraction(service, actor, third, third_line, files)
        service.decide(actor, third.id, "valider")
        assert control.previous_statements[-1] == {
            "source": f"Décompte #{later.id} · 2025-02 · v1",
            "lines": [{"code": "A102", "cumulative_quantity": "115"}],
        }
        retroactive, = service.deposit_batch(actor, market_id, [Deposit("2025-01", store(files))])
        ready_extraction(service, actor, retroactive, LINE, files)
        with pytest.raises(WorkflowError, match="période ultérieure"):
            service.decide(actor, retroactive.id, "valider")


def test_parallel_validations_recheck_history_after_market_lock(workflow_state):
    factory, files, _, bureau_id, market_id = workflow_state
    control = FixtureControl()
    with factory() as db:
        service = Workflow(db, files, control)
        actor = db.get(User, bureau_id)
        early, late = service.deposit_batch(actor, market_id, [
            Deposit("2025-01", store(files)), Deposit("2025-02", store(files)),
        ])
        for document in (early, late):
            ready_extraction(service, actor, document, LINE, files)
        early_id, late_id = early.id, late.id

    holding_market, release_market, second_started = Event(), Event(), Event()

    class HoldingControl(FixtureControl):
        def check(self, lines, contract, previous_statement, totals):
            holding_market.set()
            assert release_market.wait(5)
            return super().check(lines, contract, previous_statement, totals)

    def validate(identifier, chosen_control, started=None):
        with factory() as db:
            actor = db.get(User, bureau_id)
            if started is not None:
                started.set()
            Workflow(db, files, chosen_control).decide(actor, identifier, "valider")

    with ThreadPoolExecutor(2) as pool:
        earlier = pool.submit(validate, early_id, HoldingControl())
        try:
            assert holding_market.wait(5)
            later = pool.submit(validate, late_id, control, second_started)
            assert second_started.wait(5)
        finally:
            release_market.set()
        earlier.result(timeout=6)
        with pytest.raises(WorkflowError, match="exige une justification"):
            later.result(timeout=6)
    with factory() as db:
        assert db.get(Decompte, early_id).status == "VALIDE"
        assert db.get(Decompte, late_id).status == "EN_ALERTE"


def test_invoice_round_half_up_is_exact_for_negative_adjustments():
    status, results = evaluate_invoice({
        "amount_ht": "-0.025", "vat_rate": "20", "vat_amount": "-0.01", "amount_ttc": "-0.035",
    })
    assert status == "CONFORME"
    assert results["expected_vat"] == "-0.01"
    assert results["expected_ttc"] == "-0.035000"
    assert evaluate_invoice({**INVOICE, "vat_amount": "20.00"})[0] == "BLOQUE"


def test_original_checksum_is_verified_before_http_upload(tmp_path, monkeypatch):
    files = FileStore(tmp_path)
    document = store(files)
    control = DocumentControl(files)
    requests = []

    def post(endpoint, timeout, **kwargs):
        uploaded = kwargs["files"]["file"][1]
        requests.append((endpoint, hashlib.sha256(uploaded.read()).hexdigest(), kwargs["params"]))
        return {"lines": [LINE], "issues": []}

    monkeypatch.setattr(control, "_post", post)
    assert control.extract(document.name, document.path, document.sha256)["lines"] == [LINE]
    broken = replace(document, sha256="0" * 64)
    with pytest.raises(DocumentControlError, match="empreinte"):
        control.extract(broken.name, broken.path, broken.sha256)
    assert control.extract_board(document)["lines"] == [LINE]
    with pytest.raises(DocumentControlError, match="empreinte"):
        control.extract_board(broken)
    legacy = replace(document, name="historique.XLSX")
    assert control.extract(legacy.name, legacy.path, legacy.sha256)["lines"] == [LINE]
    legacy = replace(document, name="historique.JPG")
    assert control.extract(legacy.name, legacy.path, legacy.sha256)["lines"] == [LINE]
    assert requests == [
        ("/extract", document.sha256, None),
        ("/extract-board", document.sha256, None),
        ("/extract", document.sha256, {"legacy_xlsx": "true"}),
        ("/extract", document.sha256, {"legacy_image": "true"}),
    ]
