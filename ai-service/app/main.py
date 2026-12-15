from fastapi import FastAPI

from .controllers import controls, documents
from .services.extraction import DocumentReadError
from .utils.responses import unreadable_document


def create_app() -> FastAPI:
    app = FastAPI(
        title="Contrôle des décomptes",
        description="Extraction documentaire locale et moteur de contrôle contractuel.",
        version="1.0.0",
    )
    app.add_exception_handler(DocumentReadError, unreadable_document)
    app.add_api_route("/health", health, tags=["Service"])
    app.include_router(documents.router)
    app.include_router(controls.router)
    return app


def health() -> dict[str, str]:
    return {"status": "ok"}


app = create_app()
