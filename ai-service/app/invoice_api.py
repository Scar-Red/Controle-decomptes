from fastapi import FastAPI

from .controllers import invoices
from .utils.responses import register_document_errors


def create_app() -> FastAPI:
    app = FastAPI(title="Extraction de factures et décomptes", version="1.0.0")
    register_document_errors(app)
    app.include_router(invoices.router)

    @app.get("/health", tags=["Service"])
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
