from fastapi import FastAPI
from .controllers import controls, documents, invoices, ocr
from .utils.responses import register_document_errors


def create_app() -> FastAPI:
    app = FastAPI(
        title="Contrôle des décomptes",
        description="Extraction documentaire locale et moteur de contrôle contractuel.",
        version="1.0.0",
    )
    register_document_errors(app)
    app.add_api_route("/health", health, tags=["Service"])
    app.include_router(documents.router)
    app.include_router(controls.router)
    app.include_router(invoices.router, include_in_schema=False)
    app.include_router(ocr.router)
    return app


def health() -> dict[str, str]:
    return {"status": "ok"}


app = create_app()
