import json
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from starlette.datastructures import UploadFile

from .db import User
from .files import DOCUMENT_FORMATS, IMAGE_FORMATS, MAX_FILE_SIZE, FileError, validate_document
from .web import EXTRACTION_PREVIEW_PATH, ActiveUser, Form, field, render, store_for
from .workflow import DocumentControl, DocumentControlError


router = APIRouter()
PREVIEW_TIMEOUT = 630
PROFILES = {
    "texte": "Texte libre",
    "decompte": "Décompte",
    "facture": "Facture",
    "bordereau": "Bordereau de prix",
}


def preview_page(request: Request, user: User, profile: str = "texte", **context):
    return render(
        request, "extraction_preview", user,
        profiles={key: name for key, name in PROFILES.items() if user.can_review or key not in {"decompte", "facture"}},
        selected_profile=profile,
        **context,
    )


@router.get(EXTRACTION_PREVIEW_PATH)
def preview_form(request: Request, user: ActiveUser):
    return preview_page(request, user)


@router.post(EXTRACTION_PREVIEW_PATH)
def preview_extraction(request: Request, user: ActiveUser, form: Form):
    profile = field(form, "profile")
    glm_only = field(form, "glm_only") == "1"
    if profile not in PROFILES:
        return preview_page(request, user, status_code=422, errors={"profile": "Sélectionnez un type de document."})
    if profile in {"decompte", "facture"} and not user.can_review:
        raise HTTPException(403)

    upload = form.get("file")
    try:
        if not isinstance(upload, UploadFile) or not upload.filename:
            raise FileError(f"Sélectionnez un document {DOCUMENT_FORMATS}.")
        if upload.size is not None and upload.size > MAX_FILE_SIZE:
            return preview_page(
                request, user, profile, status_code=413,
                errors={"file": "Un document ne peut pas dépasser 20 Mio."},
            )
        name = validate_document(upload)
        document_control = DocumentControl(store_for(request))
        params = {"profile": profile}
        engines = ("GLM-OCR",)
        if not glm_only and Path(name).suffix in IMAGE_FORMATS:
            params["allow_fallback"] = "true"
            engines = ("GLM-OCR", "Tesseract")
        payload = document_control.extract_upload(
            name, upload.file, "/extract-document", params=params, timeout=PREVIEW_TIMEOUT,
        )
        if payload.get("engine") not in engines or payload.get("profile") != profile or not isinstance(payload.get("result"), dict):
            raise DocumentControlError("Le résultat du test OCR est incomplet ou illisible.", status_code=502)
    except FileError as error:
        return preview_page(request, user, profile, status_code=422, errors={"file": str(error)})
    except DocumentControlError as error:
        if error.status_code >= 500:
            return preview_page(request, user, profile, status_code=error.status_code, service_error=str(error), glm_only=glm_only)
        return preview_page(request, user, profile, status_code=error.status_code, errors={"file": str(error)})

    return preview_page(
        request, user, profile, file_name=name,
        glm_only=glm_only, fallback_used=payload["engine"] == "Tesseract",
        extracted_json=json.dumps(payload, ensure_ascii=False, indent=2),
    )
