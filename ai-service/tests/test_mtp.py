import base64
import json

import httpx
import pytest

from app.services.glm_ocr import GlmOcr, GlmOcrError


@pytest.fixture
def mtp(monkeypatch, tmp_path):
    monkeypatch.setenv("GLM_OCR_BACKEND", "mtp")
    monkeypatch.setenv("GLM_OCR_MODEL_DIR", str(tmp_path))
    client = httpx.Client

    def connect(handler):
        monkeypatch.setattr(httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(handler), **kw))
        model = GlmOcr.connect()
        assert model is not None
        return model

    return connect


@pytest.mark.parametrize("table", [False, True])
def test_mtp_receives_only_the_png_and_ocr_prompt(mtp, table):
    def respond(request):
        assert str(request.url) == "http://ocr-mtp:8080/v1/chat/completions"
        payload = json.loads(request.content)
        assert payload["model"] == "zai-org/GLM-OCR" and payload["temperature"] == 0
        image, prompt = payload["messages"][0]["content"]
        assert base64.b64decode(image["image_url"]["url"].split(",")[1]) == b"page"
        assert prompt["text"] == ("Table Recognition:" if table else "Text Recognition:")
        text = "<table><tr><td>OBJET</td><td>12</td></tr></table>" if table else "Test"
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": text}}]})

    rows = mtp(respond).read(b"page", table=table, timeout=2, required=True)
    assert rows == ([["OBJET", "12"]] if table else [["Test"]])


@pytest.mark.parametrize(("fault", "status"), [("offline", 503), ("timeout", 504), ("truncated", 502), ("invalid", 502)])
def test_mtp_handling_of_incomplete_results_and_unavailability(mtp, fault, status):
    def respond(request):
        if fault == "offline":
            raise httpx.ConnectError("unavailable")
        if fault == "timeout":
            raise httpx.ReadTimeout("timeout")
        if fault == "truncated":
            return httpx.Response(200, json={"choices": [{"finish_reason": "length", "message": {"content": "half"}}]})
        return httpx.Response(200, json={"choices": []})

    model = mtp(respond)
    with pytest.raises(GlmOcrError) as error:
        model.read(b"page", table=True, timeout=2, required=True)
    assert error.value.status_code == status
    assert model.read(b"page", table=True, timeout=2, required=False) == []
