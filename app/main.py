from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.core.config import settings
from app.db.session import Base, engine
from app.models import CreatorAnalysis, Creator, Campaign, Investment  # noqa: F401,unused-import — registers models with Base
from app.routers import creators, campaigns


@asynccontextmanager
async def lifespan(_app: FastAPI):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield


app = FastAPI(title=settings.app_name, debug=settings.debug, lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "https://fanzfolio.com"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(creators.router, prefix="/api/v1")
app.include_router(campaigns.router, prefix="/api/v1")


@app.get("/health")
def health():
    return {"status": "ok"}
