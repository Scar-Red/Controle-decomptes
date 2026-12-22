import asyncio
from io import BytesIO
from time import monotonic
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.invoice_api import app
from app.main import app as ai_app
from app.services.remote_ocr import RemoteGlmOcr
from app.services.synthesis_extraction import GridRow, grids, read_individual_rows, read_located_table, read_table
from test_api import pdf


HEADER = ["OBJET", "%", "CUMUL A DATE", "CUMUL PRECEDENT", "SITUATION DECOMPTE"]
ROWS = [
    HEADER, ["TRAVAUX", "-", "1 500,00", "1 000,00", "500,00"],
    ["", "", "", "", ""],
    ["RETENUE", "CB", "-", "-", "-"],
    ["DEDUCTION", "0", "-120,50", "", "-20,00"],
]
FIELDS = ("object", "percentage", "date roll-up", "previous roll-up", "situation counts")


def test_synthesis_endpoint_preserves_exact_fields_and_separators(monkeypatch):
    class Model:
        def read(self, image, *, table, timeout, required):
            assert table and required
            return ROWS

    monkeypatch.setattr("app.services.glm_ocr.GlmOcr.connect", Model)
    monkeypatch.setattr("app.services.pdf_extraction.scan_rotation",
                        lambda *_: pytest.fail("La page de synthèse a déjà été orientée."))
    with TestClient(app) as client:
        response = client.post("/extract-invoice?type_document=synthese&strict_ocr=true",
                               files={"file": ("synthese.pdf", pdf(native=False))})
    assert response.status_code == 200
    result = response.json()
    assert result == [
        {"object": "TRAVAUX", "percentage": "0.00", "date roll-up": "1500.00",
         "previous roll-up": "1000.00", "situation counts": "500.00"},
        dict.fromkeys(FIELDS, ""),
        {"object": "RETENUE", "percentage": "CB", "date roll-up": "0.00",
         "previous roll-up": "0.00", "situation counts": "0.00"},
        {"object": "DEDUCTION", "percentage": "0.00", "date roll-up": "-120.50",
         "previous roll-up": "", "situation counts": "-20.00"},
    ]


def test_synthesis_keeps_consecutive_separators_and_numeric_dashes():
    data = read_table([HEADER, ROWS[1], [], ["___"] * 5, ROWS[3]])
    assert [row.model_dump(by_alias=True) for row in data[1:3]] == [dict.fromkeys(FIELDS, "")] * 2
    assert len(data) == 4 and data[3].date_roll_up == "0.00"


def test_grid_recovers_a_blank_line_omitted_by_ocr():
    with Image.new("RGB", (1100, 450), "white") as page:
        draw = ImageDraw.Draw(page)
        for x in range(50, 1051, 200):
            draw.line((x, 50, x, 350), fill="black", width=3)
        for y in range(50, 351, 60):
            draw.line((50, y, 1050, y), fill="black", width=3)
        for y in (70, 130, 250, 310):
            draw.rectangle((65, y, 100, y + 10), fill="black")
        grid, = grids(page)
    assert [row.blank for row in grid] == [False, False, True, False, False]
    extracted = read_table([ROWS[0], ROWS[1], ROWS[3], ROWS[4]], grid)
    assert extracted[1].model_dump(by_alias=True) == dict.fromkeys(FIELDS, "")


def test_synthesis_preserves_blank_and_unreadable_rows():
    grid = [GridRow(index * 30, (index + 1) * 30, (0, 100, 200, 300, 400, 500), blank)
            for index, blank in enumerate((False, False, True, False, False))]
    extracted = read_located_table([HEADER, ROWS[1], [], [], ROWS[4]], grid)
    assert extracted is not None
    assert extracted[1].model_dump(by_alias=True) == dict.fromkeys(FIELDS, "")
    assert extracted[2].model_dump(by_alias=True) == dict.fromkeys(FIELDS, "")
    assert extracted[3].model_dump(by_alias=True)["previous roll-up"] == ""


def test_synthesis_individual_ocr_keeps_empty_rows_in_order():
    class Model:
        def read(self, image, *, table, timeout, required):
            return [HEADER]

    reader = SimpleNamespace(glm=Model(), glm_deadline=monotonic() + 10, force_glm=True)
    grid = [GridRow(10 + index * 30, 40 + index * 30, (5, 105, 205, 305, 405, 505), blank)
            for index, blank in enumerate((False, True, False))]
    with Image.new("RGB", (510, 110), "white") as page:
        extracted = read_individual_rows(page, grid, reader)
    assert extracted is not None
    assert [row.model_dump(by_alias=True) for row in extracted] == [
        dict.fromkeys(FIELDS, ""), dict.fromkeys(FIELDS, ""),
    ]


def test_remote_batch_has_concurrent_requests_and_preserves_input_order(monkeypatch):
    monkeypatch.setenv("GLM_OCR_BATCH_SIZE", "2")
    client_type = httpx.AsyncClient
    active = maximum = count = 0

    async def serve(request):
        nonlocal active, maximum, count
        active += 1
        maximum = max(maximum, active)
        index = count
        count += 1
        await asyncio.sleep(.02 if index == 0 else .01)
        active -= 1
        return httpx.Response(200, json=[[str(index)]])

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client_type(transport=httpx.MockTransport(serve), **kwargs))
    rows = RemoteGlmOcr("http://ai").read_many([b"a", b"b", b"c"], table=True, timeout=1, required=True)
    assert maximum == 2 and rows == [[["0"]], [["1"]], [["2"]]]


def test_statement_batches_pages_and_keeps_source_order(monkeypatch):
    output = BytesIO()
    with Image.new("RGB", (400, 100), "white") as first, Image.new("RGB", (400, 100), "black") as second:
        first.save(output, format="PDF", save_all=True, append_images=[second])
    monkeypatch.setenv("GLM_OCR_SERVICE_URL", "http://ai:8001")
    monkeypatch.setenv("GLM_OCR_BATCH_SIZE", "2")
    monkeypatch.setattr("app.services.pdf_extraction.shutil.which", lambda _: None)

    def batch(self, images, *, table, timeout, required):
        assert len(images) == 2 and table and required
        header = ["Code", "U", "Qté marché", "Qté précédente", "Qté du mois", "Qté cumulée", "PU HT", "Montant HT"]
        return [
            [header, [f"A{index}", "m3", "4", "1", "1", "2", "50", "100"]]
            for index in (1, 2)
        ]

    monkeypatch.setattr(RemoteGlmOcr, "read_many", batch)
    with TestClient(app) as client:
        response = client.post("/extract-invoice?type_document=decompte&strict_ocr=true",
                               files={"file": ("decompte.pdf", output.getvalue())})
    assert response.status_code == 200 and [row["code"] for row in response.json()] == ["A1", "A2"]


def test_ai_synthesis_proxy_preserves_public_aliases(monkeypatch):
    monkeypatch.setenv("INVOICE_SERVICE_URL", "http://invoice:8002")
    client_type = httpx.Client
    expected = dict.fromkeys(FIELDS, "")

    def forward(request):
        assert request.url.path == "/internal/extract-synthesis"
        return httpx.Response(200, json={"records": [expected]})

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: client_type(transport=httpx.MockTransport(forward), **kwargs))
    with TestClient(ai_app) as client:
        response = client.post("/extract-document?profile=synthese", files={"file": ("synthese.pdf", pdf(native=False))})
    assert response.status_code == 200 and response.json() == [expected]
