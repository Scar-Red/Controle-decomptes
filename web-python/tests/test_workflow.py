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
from app.utils.files import FileStore
from app.worker import claim_job, finish_job, process_one, queued_file
from app.services.workflow import (
    Deposit, DocumentControl, DocumentControlError, Workflow, WorkflowError, evaluate_invoice,
    invoice_statement_comparison, statement_identity,
)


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
        with pytest.raises(WorkflowError, match="Confirmez le total HT du décompte"):
            service.decide(bureau, identifier, "valider")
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


def test_invoice_can_be_attached_before_statement_extraction_finishes(workflow_state):
    factory, files, direction_id, bureau_id, market_id = workflow_state
    control = FixtureControl()
    with factory() as db:
        bureau = db.get(User, bureau_id)
        service = Workflow(db, files, control)
        statement, = service.deposit_batch(bureau, market_id, [Deposit("2025-01", store(files))])
        assert service.can_attach_invoice(statement) and not service.can_edit(statement)
        denied = store(files, "denied.pdf", "factures")
        with pytest.raises(WorkflowError) as error:
            service.attach_invoice(db.get(User, direction_id), statement.id, denied)
        assert error.value.status_code == 403
        assert not files.open_path(denied.path).exists()
        attached = service.attach_invoice(bureau, statement.id, store(files, "attached.pdf", "factures"))
        assert service.current_invoice(statement.id).id == attached.id
        assert statement.status == "EXTRACTION_EN_COURS"
        newer, = service.deposit_batch(bureau, market_id, [Deposit("2025-01", store(files))])
        assert not service.can_attach_invoice(statement) and service.can_attach_invoice(newer)
        with pytest.raises(WorkflowError, match="ne peut plus recevoir"):
            service.attach_invoice(bureau, statement.id, store(files, "superseded.pdf", "factures"))


@pytest.mark.parametrize("disposition", ["deleted_before_ocr", "deleted_during_ocr", "rejected"])
def test_deletion_cancels_pending_invoice_analysis_without_changing_rejection(workflow_state, disposition):
    factory, files, _, bureau_id, market_id = workflow_state
    ocr_calls = []

    class ObservedControl(FixtureControl):
        def extract_invoice(self, *document):
            ocr_calls.append(document)
            return super().extract_invoice(*document)

    control = ObservedControl()
    with factory() as db:
        service = Workflow(db, files, control)
        statement, = service.deposit_batch(db.get(User, bureau_id), market_id, [Deposit(
            "2025-01", store(files), store(files, "invoice.pdf", "factures"),
        )])
        statement_id = statement.id
        original_paths = (statement.file_path, service.current_invoice(statement_id).file_path)
    assert process_one(factory, files, control)

    job = None
    if disposition == "deleted_during_ocr":
        with factory() as db:
            job = claim_job(db, 10)
            assert job.kind == "extract_invoice"
            document = queued_file(db, job)
        assert document is not None
        result = control.extract_invoice(*document)

    with factory() as db:
        service = Workflow(db, files, control)
        actor = db.get(User, bureau_id)
        if disposition == "rejected":
            service.decide(actor, statement_id, "rejeter", "Rejet ordinaire.")
        else:
            service.delete_statement(actor, statement_id, statement_identity(db.get(Decompte, statement_id)))

    if job is not None:
        with factory() as db:
            assert not finish_job(db, Workflow(db, files, control), job, result)
    elif disposition == "rejected":
        assert process_one(factory, files, control)
    assert not process_one(factory, files, control)
    assert bool(ocr_calls) == (disposition != "deleted_before_ocr")

    with factory() as db:
        invoice = Workflow(db, files, control).current_invoice(statement_id)
        if disposition == "rejected":
            assert invoice.status == "A_CONTROLER"
            assert any(event.action == "FACTURE_CONTROLE" for event in db.get(Decompte, statement_id).events)
        else:
            assert invoice is None and db.get(Decompte, statement_id) is None
            assert db.scalars(select(PythonJob)).all() == []
            assert not any(files.open_path(path).exists() for path in original_paths)


def test_deleting_a_validated_reference_invalidates_dependent_validations(workflow_state):
    factory, files, _, bureau_id, market_id = workflow_state
    with factory() as db:
        bureau = db.get(User, bureau_id)
        workflow = Workflow(db, files, FixtureControl())
        first, later = workflow.deposit_batch(bureau, market_id, [
            Deposit("2025-01", store(files)), Deposit("2025-02", store(files)),
        ])
        ready_extraction(workflow, bureau, first, LINE, files)
        workflow.decide(bureau, first.id, "valider")
        later_line = {**LINE, "previous_quantity": "40"}
        ready_extraction(workflow, bureau, later, later_line, files)
        workflow.decide(bureau, later.id, "valider")
        assert workflow.delete_statement(bureau, first.id, statement_identity(first))
        assert db.get(Decompte, first.id) is None
        assert later.status == "A_CONTROLER" and later.validated_at is None
        assert workflow.previous_statement_reference(later)["stale"]


def test_invoice_comparison_shows_provisional_difference_and_requires_complete_totals():
    statement = SimpleNamespace(
        status="A_CONTROLER", lines=[{"page": 1}, {"page": 2}],
        totals=[{"page": 1, "amount_ht": "400"}, {"page": 2, "amount_ht": "600"}],
    )
    invoice = SimpleNamespace(status="A_CONTROLER", results={"fields": {"amount_ht": "1100.01"}})
    assert invoice_statement_comparison(statement, invoice) == {
        "invoice_ht": "1100.01", "statement_ht": "1000", "difference": "100.01",
        "status": "A_CONTROLER", "tolerance": "100",
    }
    statement.status = invoice.status = "CONFORME"
    assert invoice_statement_comparison(statement, invoice)["status"] == "BLOQUE"
    invoice.results = {"fields": {"amount_ht": "1100.00"}}
    assert invoice_statement_comparison(statement, invoice)["status"] == "CONFORME"
    statement.totals.pop()
    assert invoice_statement_comparison(statement, invoice)["statement_ht"] is None
    assert invoice_statement_comparison(statement, invoice)["status"] == "EN_ATTENTE"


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
            "lines": [line], "issues": [{"rule": "RM-07", "message": "Confirmez les valeurs lues par OCR.",
                                         "evidence": {"page": 1, "ocr": "GLM-OCR"}}],
        })
        db.commit()
        assert record.status == "A_CONTROLER"
        assert [anomaly["rule"] for anomaly in record.anomalies] == ["RM-04"]
        with pytest.raises(WorkflowError, match="doit être contrôlé"):
            service.decide(bureau, record.id, "valider", "Report confirmé.")
        service.confirm_extraction(bureau, record.id)
        assert record.lines == [line] and record.status == "EN_ALERTE"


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
        assert service.previous_statement_reference(later) == {
            "id": first.id, "period": "2025-01", "version": 1, "known": True, "stale": False,
        }
        service.decide(actor, replacement.id, "valider")
        assert first.superseded_at is not None and replacement.superseded_at is None
        assert not later.anomalies
        assert service.previous_statement_reference(later) == {
            "id": replacement.id, "period": "2025-01", "version": 2, "known": True, "stale": False,
        }
        service.decide(actor, later.id, "valider")
        assert control.previous_statements[-1] == {
            "source": f"Décompte #{replacement.id} · 2025-01 · v2",
            "lines": [{"code": "A102", "cumulative_quantity": "75", "unit_price": "250"}],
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
            "lines": [{"code": "A102", "cumulative_quantity": "115", "unit_price": "250"}],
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


@pytest.mark.parametrize("order", [(0, 1, 2), (2, 1, 0), (1, 0, 2)])
def test_batch_uses_saved_cumulative_quantities_before_approval(workflow_state, order):
    factory, files, _, bureau_id, market_id = workflow_state
    with factory() as db:
        service = Workflow(db, files, FixtureControl())
        actor = db.get(User, bureau_id)
        third, first, second = service.deposit_batch(actor, market_id, [
            Deposit(f"2025-0{month}", store(files, f"DP{month}.pdf")) for month in (3, 1, 2)
        ])
        records = [first, second, third]
        for index in order:
            opening, monthly, cumulative = [
                ("0", "2535.00", "2535.00"), ("2535.00", "1677.43", "4212.43"),
                ("4212.43", "3059.63", "7272.06"),
            ][index]
            line = dict(LINE, previous_quantity=opening, month_quantity=monthly, cumulative_quantity=cumulative)
            service.store_extraction(records[index].id, 1, {"lines": [line], "issues": []})
            db.commit()
            assert not records[index].anomalies
            if index and not records[index-1].lines:
                assert records[index].status == "A_CONTROLER"
        ids = [r.id for r in records]
    with factory() as db:
        service = Workflow(db, files, FixtureControl())
        first, second, third = [db.get(Decompte, key) for key in ids]
        assert all(r.status == "CONFORME" and not r.anomalies for r in (first, second, third))
        assert service.previous_statement_reference(second)["id"] == first.id
        assert service.previous_statement_reference(third)["id"] == second.id
        assert service.previous_statement_reference(third)["provisional"]


def test_pending_reference_does_not_hide_discrepancies_or_allow_approval(workflow_state):
    factory, files, _, bureau_id, market_id = workflow_state
    with factory() as db:
        actor = db.get(User, bureau_id)
        service = Workflow(db, files, FixtureControl())
        first, second = service.deposit_batch(actor, market_id, [
            Deposit("2025-01", store(files)), Deposit("2025-02", store(files)),
        ])
        ready_extraction(service, actor, second, dict(LINE, previous_quantity="39"), files)
        assert second.anomalies == [] and service.previous_statement_reference(second)["pending"]
        service.store_extraction(first.id, 1, {"lines": [LINE], "issues": [{"rule": "RM-07"}]})
        db.commit()
        assert second.anomalies == [{"rule": "RM-04", "expected": "40", "severity": "ALERTE"}]
        with pytest.raises(WorkflowError, match="précédent"):
            service.decide(actor, second.id, "valider", "Justification")
        service.retry(actor, first.id)
        assert service.previous_statement_reference(second)["stale"]
        service.store_extraction(first.id, 2, {"lines": [dict(LINE, cumulative_quantity="39")], "issues": []})
        db.commit()
        assert second.status == "CONFORME" and not second.anomalies
        assert not service.previous_statement_reference(second)["stale"]


def test_parallel_worker_saves_out_of_order_results_and_rechecks(workflow_state):
    factory, files, _, bureau_id, market_id = workflow_state
    first_started, release = Event(), Event()

    class ParallelControl(FixtureControl):
        def extract(self, name, *document):
            if name == "DP1.pdf":
                first_started.set()
                assert release.wait(10)
                return {"lines": [LINE], "issues": []}
            return {"lines": [dict(LINE, previous_quantity="40", cumulative_quantity="80")], "issues": []}

    control = ParallelControl()
    with factory() as db:
        first, second = Workflow(db, files, control).deposit_batch(db.get(User, bureau_id), market_id, [
            Deposit("2025-01", store(files, "DP1.pdf")), Deposit("2025-02", store(files, "DP2.pdf")),
        ])
    with ThreadPoolExecutor(2) as pool:
        first_task = pool.submit(process_one, factory, files, control)
        try:
            assert first_started.wait(5)
            assert pool.submit(process_one, factory, files, control).result(timeout=5)
            with factory() as db:
                pending = db.get(Decompte, second.id)
                assert pending.lines[0]["cumulative_quantity"] == "80"
                assert pending.status == "A_CONTROLER" and not pending.anomalies
        finally:
            release.set()
        assert first_task.result(timeout=5)
    with factory() as db:
        done = db.get(Decompte, second.id)
        assert done.status == "CONFORME" and not done.anomalies
        assert Workflow(db, files, control).previous_statement_reference(done)["id"] == first.id
        assert [j.status for j in db.scalars(select(PythonJob))] == ["done", "done"]


def test_failed_check_preserves_readings_and_allows_retry_without_ocr(workflow_state):
    factory, files, _, bureau_id, market_id = workflow_state

    class Unavailable(FixtureControl):
        def check(self, *args):
            raise DocumentControlError("Contrôle indisponible")

    with factory() as db:
        actor = db.get(User, bureau_id)
        service = Workflow(db, files, Unavailable())
        first, second = service.deposit_batch(actor, market_id, [
            Deposit("2025-01", store(files)), Deposit("2025-02", store(files)),
        ])
        service.store_extraction(second.id, 1, {"lines": [dict(LINE, previous_quantity="40")], "issues": []})
        service.store_extraction(first.id, 1, {"lines": [LINE], "issues": []})
        db.commit()
        for record in (first, second):
            assert record.status == "A_CONTROLER" and record.lines
            assert service.previous_statement_reference(record)["retry"]
            Workflow(db, files, FixtureControl()).recheck(actor, record.id)
            assert record.status == "CONFORME" and not record.anomalies


def test_rejected_provisional_reference_reuses_valid_history_without_new_ocr(workflow_state):
    factory, files, _, bureau_id, market_id = workflow_state
    with factory() as db:
        actor = db.get(User, bureau_id)
        service = Workflow(db, files, FixtureControl())
        first, intermediate, last = service.deposit_batch(actor, market_id, [
            Deposit(f"2025-0{month}", store(files)) for month in (1, 2, 3)
        ])
        ready_extraction(service, actor, first, LINE, files)
        service.decide(actor, first.id, "valider")
        for item, cumulative in [(intermediate, "70"), (last, "80")]:
            line = dict(LINE, previous_quantity="40", cumulative_quantity=cumulative)
            service.store_extraction(item.id, 1, {"lines": [line], "issues": []})
            db.commit()
        assert last.anomalies[0]["expected"] == "70"
        service.decide(actor, intermediate.id, "rejeter", "Dépôt erroné")
        assert service.previous_statement_reference(last)["id"] == first.id
        assert last.status == "CONFORME" and last.extraction_attempt == 1
        assert last.lines[0]["cumulative_quantity"] == "80"


def test_failed_predecessor_is_not_zero_or_an_older_period(workflow_state):
    factory, files, _, bureau_id, market_id = workflow_state
    with factory() as db:
        actor = db.get(User, bureau_id)
        service = Workflow(db, files, FixtureControl())
        first, second, third = service.deposit_batch(actor, market_id, [
            Deposit(f"2025-0{month}", store(files)) for month in (1, 2, 3)
        ])
        ready_extraction(service, actor, first, LINE, files)
        service.decide(actor, first.id, "valider")
        service.store_extraction(second.id, 1, None)
        service.store_extraction(third.id, 1, {"lines": [dict(LINE, previous_quantity="80")], "issues": []})
        db.commit()
        assert service.previous_statement_reference(third)["unreadable"]
        assert third.status == "A_CONTROLER" and not third.anomalies
        service.retry(actor, second.id)
        service.store_extraction(second.id, 2, {
            "lines": [dict(LINE, previous_quantity="40", cumulative_quantity="80")], "issues": [],
        })
        db.commit()
        assert third.status == "CONFORME" and not third.anomalies
        assert service.previous_statement_reference(third)["id"] == second.id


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
        ("/internal/extract-statement", document.sha256, None),
        ("/extract-board", document.sha256, None),
        ("/internal/extract-statement", document.sha256, {"legacy_xlsx": "true"}),
        ("/internal/extract-statement", document.sha256, {"legacy_image": "true"}),
    ]
