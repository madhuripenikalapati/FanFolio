from fastapi import APIRouter

from .auth import router as auth_router
from .creators import router as creators_router
from .investments import router as investments_router

router = APIRouter()
router.include_router(auth_router, prefix="/auth", tags=["auth"])
router.include_router(creators_router, prefix="/creators", tags=["creators"])
router.include_router(investments_router, prefix="/investments", tags=["investments"])

__all__ = ["router"]