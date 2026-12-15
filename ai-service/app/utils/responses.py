from fastapi import Request
from fastapi.responses import JSONResponse

from ..services.extraction import DocumentReadError


async def unreadable_document(_request: Request, error: DocumentReadError) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": str(error)})
