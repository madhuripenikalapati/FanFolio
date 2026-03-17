from fastapi import FastAPI

from app.core.config import settings
from app.routers import creators

app = FastAPI(title=settings.app_name, debug=settings.debug)

app.include_router(creators.router, prefix="/api/v1")


@app.get("/health")
def health():
    return {"status": "ok"}
