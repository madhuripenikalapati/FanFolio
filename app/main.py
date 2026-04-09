from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.core.config import settings
from app.db.session import Base, engine
from app.models import CreatorAnalysis, Creator  # noqa: F401 — registers models with Base
from app.routers import creators


@asynccontextmanager
async def lifespan(_app: FastAPI):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield


app = FastAPI(title=settings.app_name, debug=settings.debug, lifespan=lifespan)

app.include_router(creators.router, prefix="/api/v1")


@app.get("/health")
def health():
    return {"status": "ok"}
