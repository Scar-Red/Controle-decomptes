import sys
from contextlib import nullcontext
from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.services.glm_ocr import load_transformers, output_rows
from app.main import app
from app.services.pdf_extraction import GLM_PREVIEW_SECONDS, PageRows, Word, normalize_image
from app.utils.statement_scan import png, rotate_scan, table_strips
from test_api import pdf


def scan(format: str = "PDF") -> bytes:
    output = BytesIO()
    with Image.new("RGB", (400, 100), "white") as image:
        image.save(output, format=format)
    return output.getvalue()


def test_image_normalization_orients_phone_photos_and_flattens_png_transparency():
    jpeg = BytesIO()
    with Image.new("RGB", (10, 20)) as image:
        exif = image.getexif()
        exif[274] = 6
        image.save(jpeg, "JPEG", exif=exif)
    with Image.open(BytesIO(normalize_image(jpeg.getvalue(), ".jpeg"))) as page:
        assert page.size == (20, 10)
        assert page.mode == "RGB"

    png = BytesIO()
    with Image.new("RGBA", (10, 20), (0, 0, 0, 0)) as image:
        image.save(png, "PNG")
    with Image.open(BytesIO(normalize_image(png.getvalue(), ".png"))) as page:
        assert page.getpixel((0, 0)) == (255, 255, 255)


def fixture_transformers(monkeypatch, tmp_path, content, *, ready=True):
    monkeypatch.setenv("GLM_OCR_MODEL_DIR", str(tmp_path))
    if ready:
        (tmp_path / "config.json").touch()
        (tmp_path / "model.safetensors").touch()
    sent = []

    class Inputs(dict):
        def to(self, *, device, dtype):
            assert (device, dtype) == ("cpu", "float32")
            return self

    class Processor:
        def apply_chat_template(self, messages, **options):
            image, text = messages[0]["content"]
            assert messages[0]["role"] == "user"
            assert image["image"].mode == "RGB"
            assert options == {
                "tokenize": True, "add_generation_prompt": True,
                "return_dict": True, "return_tensors": "pt",
            }
            sent.append(text["text"])
            return Inputs(input_ids=SimpleNamespace(shape=(1, 3)))

        def decode(self, tokens, *, skip_special_tokens):
            assert tokens == [17, 21] and skip_special_tokens is True
            return content

    class Output:
        def __getitem__(self, selection):
            assert selection == (0, slice(3, None))
            return [17, 21]

    class Model:
        device = "cpu"
        dtype = "float32"

        def generate(self, *, input_ids, do_sample, max_new_tokens, max_time):
            assert input_ids.shape == (1, 3)
            assert do_sample is False and max_new_tokens == 4096 and max_time > 0
            return Output()

    def load(directory, device):
        sent.append((directory, device))
        assert directory == tmp_path
        return Processor(), Model(), nullcontext

    monkeypatch.setattr("app.services.glm_ocr.load_transformers", load)
    return sent


def test_transformers_loads_only_local_safetensors(monkeypatch, tmp_path):
    calls = []

    class Model:
        def to(self, device):
            assert device == "cuda"
            return self

        def eval(self):
            return self

    def processor(path, **options):
        calls.append(("processor", path, options))

    def model(path, **options):
        calls.append(("model", path, options))
        return Model()

    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(
        cuda=SimpleNamespace(is_available=lambda: True, is_bf16_supported=lambda: True),
        bfloat16="bfloat16", float32="float32", inference_mode=nullcontext,
    ))
    monkeypatch.setitem(sys.modules, "transformers", SimpleNamespace(
        AutoProcessor=SimpleNamespace(from_pretrained=processor),
        GlmOcrForConditionalGeneration=SimpleNamespace(from_pretrained=model),
    ))
    load_transformers.__wrapped__(tmp_path, "auto")

    assert calls == [
        ("processor", tmp_path, {"local_files_only": True, "trust_remote_code": False}),
        ("model", tmp_path, {"local_files_only": True, "use_safetensors": True, "dtype": "bfloat16"}),
    ]


@pytest.mark.parametrize(("profile", "content", "prompt"), [
    (
        "decompte",
        "Code Unit Quantit Quantit prcidente Quantit du mois Quantit cumul Prix unitaire HT Montant HT\n"
        "A102 m3 3 2 1 3 250,00 750,00",
        "Table Recognition:",
    ),
    (
        "facture",
        "Total HT : 1000,00\nTaux TVA : 20%\nTotal TVA : 200,00\nTotal TTC : 1200,00",
        "Text Recognition:",
    ),
])
@pytest.mark.parametrize("preview", [False, True])
def test_glm_reads_even_native_pdf_as_image(monkeypatch, tmp_path, profile, content, prompt, preview):
    sent = fixture_transformers(monkeypatch, tmp_path, content)
    monkeypatch.setattr("app.services.pdf_extraction.shutil.which", lambda _: None)
    request_path = f"/extract-document?profile={profile}" if preview else f"/extract-invoice?type_document={profile}"
    with TestClient(app) as client:
        response = client.post(request_path, files={"file": ("natif.pdf", pdf())})
    assert response.status_code == 200
    result = response.json()
    assert sent[1] == prompt
    if profile == "decompte":
        assert result[0]["previous_quantity"] == "2.00"
        assert result[0]["cumulative_quantity"] == "3.00"
    else:
        assert result[0]["Montant_TTC"] == "1200.00"


def test_pdf_preview_transcribes_native_pdf_with_glm(monkeypatch, tmp_path):
    sent = fixture_transformers(monkeypatch, tmp_path, "Résultat OCR\nDeuxième ligne")
    monkeypatch.setenv("GLM_OCR_DEVICE", "cpu")
    with TestClient(app) as client:
        response = client.post(
            "/extract-document", files={"file": ("natif.pdf", pdf(rows=[("Texte PDF natif",)]), "application/pdf")},
        )
    assert response.status_code == 200
    assert response.json() == {
        "engine": "GLM-OCR",
        "profile": "texte",
        "result": {"pages": [{"page": 1, "text": "Résultat OCR\nDeuxième ligne"}], "issues": []},
    }
    assert sent == [(tmp_path, "cpu"), "Text Recognition:"]


def test_statement_renders_and_reads_all_pdf_pages_in_order(monkeypatch):
    output = BytesIO()
    with Image.new("RGB", (400, 100), "white") as first, Image.new("RGB", (400, 100), "black") as second:
        first.save(output, format="PDF", save_all=True, append_images=[second])
    seen = []

    class Model:
        def read(self, image, *, table, timeout, required):
            assert table and timeout > 0 and not required
            with Image.open(BytesIO(image)) as page:
                assert page.format == "PNG"
                seen.append(page.convert("RGB").getpixel((0, 0)))
            header = ["Code", "Unité", "Quantité du marché", "Quantité précédente", "Quantité du mois",
                      "Quantité cumulée", "Prix unitaire HT", "Montant HT"]
            return [header, [f"A{len(seen)}", "m3", "4", "1", "1", "2", "50", "100"]]

    monkeypatch.setattr("app.services.pdf_extraction.GlmOcr.connect", Model)
    monkeypatch.setattr("app.services.pdf_extraction.shutil.which", lambda _: None)
    with TestClient(app) as client:
        response = client.post("/extract-invoice?type_document=decompte", files={"file": ("decompte.pdf", output.getvalue())})
    assert response.status_code == 200
    assert [line["code"] for line in response.json()] == ["A1", "A2"]
    assert seen == [(255, 255, 255), (0, 0, 0)]


@pytest.mark.parametrize("route", ["/extract-invoice?type_document=decompte", "/extract-invoice", "/extract-document?profile=decompte",
                                  "/extract-document?profile=facture"])
def test_accounting_extraction_rejects_new_image_uploads(route):
    with TestClient(app) as client:
        response = client.post(route, files={"file": ("scan.png", scan("PNG"))})
    assert response.status_code == 415


def test_preview_reports_model_unavailable_and_refuses_excel_and_mislabeled_images(monkeypatch, tmp_path):
    sent = fixture_transformers(monkeypatch, tmp_path, "", ready=False)

    def forbidden(*args):
        pytest.fail("Le test GLM-OCR ne doit lancer aucun autre moteur.")

    monkeypatch.setattr("app.services.pdf_extraction.ocr_rows", forbidden)
    monkeypatch.setattr("app.services.pdf_extraction.native_rows", forbidden)
    with TestClient(app) as client:
        response = client.post("/extract-document", files={"file": ("scan.png", scan("PNG"))})
        assert response.status_code == 503
        assert "GLM-OCR est indisponible" in response.json()["detail"]
        response = client.post("/extract-document", files={"file": ("table.xlsx", b"un classeur")})
        assert response.status_code == 415
        assert client.post("/extract-document", files={"file": ("scan.jpeg", scan("PNG"))}).status_code == 422
    assert sent == []


def test_pdf_preview_reports_model_timeout(monkeypatch, tmp_path):
    fixture_transformers(monkeypatch, tmp_path, "")
    monkeypatch.setattr("app.services.glm_ocr.monotonic", iter([0.0, 0.0, GLM_PREVIEW_SECONDS + 1]).__next__)
    with TestClient(app) as client:
        response = client.post("/extract-document", files={"file": ("scan.pdf", scan())})
    assert response.status_code == 504
    assert "GLM-OCR a dépassé le délai" in response.json()["detail"]


def test_invoice_pdf_keeps_time_for_inference_after_model_initialization(monkeypatch, tmp_path):
    fixture_transformers(monkeypatch, tmp_path, "Total HT : 1000,00\nTVA 20% : 200,00\nTotal TTC : 1200,00")
    monkeypatch.setattr("app.services.pdf_extraction.shutil.which", lambda _: None)
    monkeypatch.setattr("app.services.glm_ocr.monotonic", iter([0.0, 61.0, 62.0]).__next__)
    with TestClient(app) as client:
        response = client.post("/extract-invoice", files={"file": ("scan.pdf", scan())})
    assert response.status_code == 200
    assert response.json()[0]["Montant_TTC"] == "1200.00"


@pytest.mark.parametrize("cuda", [False, True])
def test_dense_image_preview_allows_inference_beyond_the_pdf_page_limit(monkeypatch, tmp_path, cuda):
    fixture_transformers(monkeypatch, tmp_path, "Texte numérisé")
    if cuda:
        monkeypatch.setenv("GLM_OCR_DEVICE", "cuda")
    monkeypatch.setattr("app.services.glm_ocr.monotonic", iter([0.0, 61.0, 62.0]).__next__)
    with TestClient(app) as client:
        response = client.post(
            "/extract-document", params={"allow_fallback": cuda}, files={"file": ("scan.jpg", scan("JPEG"))},
        )
    assert response.status_code == 200
    assert response.json()["result"]["pages"] == [{"page": 1, "text": "Texte numérisé"}]


def test_image_preview_identifies_fallback_text_after_timeout(monkeypatch, tmp_path):
    fixture_transformers(monkeypatch, tmp_path, "")
    monkeypatch.setattr("app.services.glm_ocr.monotonic", iter([0.0, 0.0, 61.0]).__next__)
    monkeypatch.setattr("app.services.pdf_extraction.shutil.which", lambda _: "tesseract")
    monkeypatch.setattr("app.services.pdf_extraction.ocr_rows", lambda *_: [[Word("Transcription", 0, 0, 50)]])
    with TestClient(app) as client:
        response = client.post(
            "/extract-document?profile=texte&allow_fallback=true", files={"file": ("scan.jpg", scan("JPEG"))},
        )
    assert response.status_code == 200
    payload = response.json()
    assert payload["engine"] == "Tesseract"
    assert payload["profile"] == "texte"
    assert payload["result"]["pages"] == [{"page": 1, "text": "Transcription"}]
    assert "délai" in payload["result"]["issues"][0]


@pytest.mark.parametrize(("ready", "content"), [(False, ""), (True, "page sans totaux identifiables")])
def test_unavailable_or_unusable_glm_uses_tesseract(monkeypatch, tmp_path, ready, content):
    sent = fixture_transformers(monkeypatch, tmp_path, content, ready=ready)
    monkeypatch.setattr("app.services.pdf_extraction.shutil.which", lambda _: "tesseract")
    monkeypatch.setattr("app.services.pdf_extraction.ocr_rows", lambda *_: [
        [Word("Total HT 1000,00", 0, 0, 50)],
        [Word("Total TVA 200,00", 0, 10, 50)],
        [Word("Total TTC 1200,00", 0, 20, 50)],
    ])
    with TestClient(app) as client:
        result = client.post("/internal/extract-invoice?legacy_image=true", files={"file": ("scan.png", scan("PNG"))}).json()
    assert len(sent) == (2 if ready else 0)
    assert result["fields"]["amount_ttc"] == "1200.00"
    assert "Tesseract" in result["issues"][0]


def test_merged_cells_preserve_column_positions():
    assert output_rows(
        "<table><tr><td rowspan='2'>A</td><td colspan='2'>B</td></tr>"
        "<tr><td>C</td><td>D</td></tr></table>",
        table=True,
    ) == [["A", "B", ""], ["", "C", "D"]]


def test_statement_control_keeps_classifications_and_reads_continuation_pages(monkeypatch):
    header = [
        "Code", "Famille", "S.Famille", "Désignation des ouvrages et des prix", "Unité", "Quantité",
        "P.U H.T.V.A", "Quantité précédente", "Quantité du mois", "Quantité cumulée", "Montant H.T.V.A",
    ]
    first = ["B9-5", "Terrassements", "Fouilles", "Tranchées", "m³", "453,00", "80", "–", "1.045,48", "1045,48", "83.638,40"]
    continuation = ["B9-6", "Terrassements", "Remblais", "Remblai", "m²", "35", "50", "11,10", "- 2,50", "8,60", "430"]
    shorter_header = [cell for index, cell in enumerate(header) if index not in (1, 2, 3)]
    shorter_line = [cell for index, cell in enumerate(first) if index not in (1, 2, 3)]

    def pages(_content, _extension, usable, **_kwargs):
        for number, cells in enumerate(([header, first], [continuation], [shorter_header, shorter_line]), start=1):
            rows = PageRows(cells=cells)
            assert usable(rows)
            yield number, rows, "GLM-OCR"

    monkeypatch.setattr("app.services.pdf_extraction.document_pages", pages)
    with TestClient(app) as client:
        response = client.post("/internal/extract-statement", files={"file": ("scan.pdf", scan())})
    assert response.status_code == 200
    result = response.json()
    first, _, shorter = result["lines"]
    assert [line["page"] for line in result["lines"]] == [1, 2, 3]
    assert (first["family"], first["subfamily"], first["designation"]) == ("Terrassements", "Fouilles", "Tranchées")
    assert all(shorter.get(field) is None for field in ("family", "subfamily", "designation"))
    assert result["records"] == [
        {
            "code": "B9-5", "previous_quantity": "0.00", "month_quantity": "1045.48",
            "cumulative_quantity": "1045.48", "unit_price": "80.00", "amount": "83638.40",
        },
        {
            "code": "B9-6", "previous_quantity": "11.10", "month_quantity": "-2.50",
            "cumulative_quantity": "8.60", "unit_price": "50.00", "amount": "430.00",
        },
        {
            "code": "B9-5", "previous_quantity": "0.00", "month_quantity": "1045.48",
            "cumulative_quantity": "1045.48", "unit_price": "80.00", "amount": "83638.40",
        },
    ]


def test_dense_scan_is_rotated_and_split_on_rules():
    with Image.new("RGB", (940, 1120), "white") as upright:
        draw = ImageDraw.Draw(upright)
        for y in range(112, 1000, 24):
            draw.line((55, y, 885, y), fill="black", width=2)
        sideways = png(upright.transpose(Image.Transpose.ROTATE_90))
    strips = table_strips(rotate_scan(sideways, 90))
    sizes = [Image.open(BytesIO(strip)).size for strip in strips]
    assert len(sizes) == 3
    assert all(width == 940 for width, _ in sizes) and sum(height for _, height in sizes) == 1120

    with Image.new("RGB", (940, 1120), "white") as compact:
        draw = ImageDraw.Draw(compact)
        for y in range(112, 1000, 24):
            draw.line((55, y, 879, y), fill="black", width=2)
        for x in range(55, 880, 103):
            draw.line((x, 112, x, 976), fill="black", width=2)
        image = png(compact)
    assert table_strips(image) == [image]


def test_plain_board_preserves_designation_and_rejects_ambiguous_price():
    header = "Code Désignation Unité Prix unitaire HT\n"
    assert output_rows(header + "A102 Terrassement courant m3 250,00", table=True)[1] == [
        "A102", "Terrassement courant", "m3", "250,00",
    ]
    assert output_rows(header + "A102 Terrassement courant m3 1 250,00", table=True) == []
