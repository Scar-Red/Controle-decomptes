import json
from decimal import Decimal
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from starlette.datastructures import UploadFile

from ..models import User
from ..utils.files import (
    BOARD_ACCEPT, DOCUMENT_FORMATS, IMAGE_FORMATS, MAX_FILE_SIZE, TEXT_ACCEPT, TEXT_FORMATS, FileError, validate_document,
)
from ..schemas.forms import form_contract
from ..views.rendering import render
from ..utils.http import EXTRACTION_PREVIEW_PATH, ActiveUser, Form, field, store_for
from ..services.workflow import STATEMENT_EXTRACTION_TIMEOUT, DocumentControl, DocumentControlError, evaluate_invoice


router = APIRouter(tags=["Aperçu de l’extraction"], default_response_class=HTMLResponse)
PROFILES = {
    "texte": "Texte libre",
    "decompte": "Décompte",
    "facture": "Facture",
    "bordereau": "Bordereau de prix",
}


def invoice_preview(result: dict) -> dict | None:
    fields = result.get("fields")
    if not isinstance(fields, dict):
        return None
    _, checked = evaluate_invoice(fields, result.get("issues", []))
    comparisons = []
    for label, field, calculated in (
        ("Montant TVA", "vat_amount", checked["expected_vat"]),
        ("Montant TTC", "amount_ttc", checked["expected_ttc"]),
    ):
        printed = checked["fields"][field]
        delta = Decimal(printed) - Decimal(calculated) if printed is not None and calculated is not None else None
        comparisons.append({
            "label": label, "printed": printed, "calculated": calculated, "difference": delta,
            "status": "A_CONTROLER" if delta is None else "BLOQUE" if delta else "CONFORME",
        })
    return {
        "details": result.get("details") or {}, "items": result.get("items") or [],
        "fields": checked["fields"], "issues": checked["issues"], "comparisons": comparisons,
    }


def preview_page(request: Request, user: User, profile: str = "texte", **context):
    return render(
        request, "extraction_preview", user,
        profiles=PROFILES if user.can_review else {"bordereau": PROFILES["bordereau"]},
        selected_profile=profile,
        board_accept=BOARD_ACCEPT,
        text_accept=TEXT_ACCEPT,
        text_formats=TEXT_FORMATS,
        **context,
    )


@router.get(EXTRACTION_PREVIEW_PATH)
def preview_form(request: Request, user: ActiveUser):
    if not (user.can_review or user.can_create_market):
        raise HTTPException(403)
    return preview_page(request, user, "texte" if user.can_review else "bordereau")


@router.post(EXTRACTION_PREVIEW_PATH, openapi_extra=form_contract("profile", optional=("glm_only",), required_files=("file",)))
def preview_extraction(request: Request, user: ActiveUser, form: Form):
    profile = field(form, "profile")
    workbook = profile == "bordereau"
    allow_images = profile == "texte"
    if not (user.can_review or (workbook and user.can_create_market)):
        raise HTTPException(403)
    glm_only = field(form, "glm_only") == "1"
    if profile not in PROFILES:
        return preview_page(request, user, status_code=422, errors={"profile": "Sélectionnez un type de document."})

    upload = form.get("file")
    try:
        if not isinstance(upload, UploadFile) or not upload.filename:
            formats = TEXT_FORMATS if allow_images else DOCUMENT_FORMATS
            raise FileError(
                "Sélectionnez un bordereau Excel au format .xlsx." if workbook else f"Sélectionnez un document au format {formats}."
            )
        if upload.size is not None and upload.size > MAX_FILE_SIZE:
            return preview_page(
                request, user, profile, status_code=413,
                errors={"file": "Un document ne peut pas dépasser 20 Mio."},
            )
        name = validate_document(upload, workbook=workbook, allow_images=allow_images)
        document_control = DocumentControl(store_for(request))
        if workbook:
            payload = document_control.extract_upload(name, upload.file, "/extract-board")
            lines, issues, warnings = payload.get("lines"), payload.get("issues"), payload.get("warnings", [])
            if (not isinstance(lines, list) or not all(isinstance(line, dict) for line in lines)
                or not all(isinstance(messages, list) and all(isinstance(item, str) for item in messages)
                           for messages in (issues, warnings))):
                raise DocumentControlError("Le résultat de l’extraction du bordereau est illisible.", status_code=502)
            result = payload
        else:
            params = {"profile": profile}
            engines = ("GLM-OCR",)
            if not glm_only and (profile in ("decompte", "facture") or Path(name).suffix in IMAGE_FORMATS):
                params["allow_fallback"] = "true"
                engines += ("Tesseract", "Lecture locale")
            payload = document_control.extract_upload(
                name, upload.file, "/extract-document", params=params, timeout=STATEMENT_EXTRACTION_TIMEOUT,
            )
            if payload.get("engine") not in engines or payload.get("profile") != profile or not isinstance(payload.get("result"), dict):
                raise DocumentControlError("Le résultat de l’extraction est incomplet ou illisible.", status_code=502)
            result = payload["result"]
    except FileError as error:
        return preview_page(request, user, profile, status_code=422, errors={"file": str(error)})
    except DocumentControlError as error:
        if error.status_code >= 500:
            return preview_page(request, user, profile, status_code=error.status_code, service_error=str(error), glm_only=glm_only)
        return preview_page(request, user, profile, status_code=error.status_code, errors={"file": str(error)})

    return preview_page(
        request, user, profile, file_name=name,
        glm_only=glm_only and not workbook, fallback_used=payload.get("engine") == "Tesseract",
        invoice_test=invoice_preview(result) if profile == "facture" else None,
        statement_test=result if profile == "decompte" and isinstance(result.get("lines"), list) else None,
        board_test=result if workbook else None,
        extracted_json=json.dumps(payload, ensure_ascii=False, indent=2),
    )
