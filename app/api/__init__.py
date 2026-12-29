"""The JSON API. The web pages use it for every change, so permissions live in one place."""

from fastapi import APIRouter

from app.api import account, documents, reports, settings

router = APIRouter(prefix="/api")
for part in (account, documents, reports, settings):
    router.include_router(part.router)
