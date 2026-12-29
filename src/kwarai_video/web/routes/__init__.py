"""All HTTP routes, grouped by what they are about."""

from fastapi import APIRouter, Depends

from ..deps import valid_ids
from . import assets, code, edit, files, media, projects, runs, shots, system

api_router = APIRouter(dependencies=[Depends(valid_ids)])
for module in (projects, shots, media, code, assets, runs, files, edit, system):
    api_router.include_router(module.router)
