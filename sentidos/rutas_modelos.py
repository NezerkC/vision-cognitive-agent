"""HTTP routes of the model finder: Hugging Face search plus how each model would run on this PC."""

import asyncio
import os

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from core.adapters.hardware_profile import HardwareProbe
from core.adapters.huggingface_catalog import HuggingFaceCatalog
from core.domain.model_fit import KvCache
from core.model_finder import ModelFinder
from core.ports.model_catalog import CatalogError

router = APIRouter(prefix="/api/modelos")

_finder = ModelFinder(HuggingFaceCatalog(token=lambda: os.environ.get("HF_TOKEN")), HardwareProbe())

_FAILURES = {
    "invalid": (400, "Ese nombre de repositorio no es válido. Tiene que ser autor/modelo."),
    "auth": (401, "Hugging Face pide permiso para este modelo. Revisá el token y aceptá su licencia en la web."),
    "not_found": (404, "Hugging Face no encontró ese modelo."),
    "rate_limited": (429, "Hugging Face limitó las consultas. Esperá unos minutos o agregá tu token."),
    "offline": (502, "No se pudo consultar Hugging Face. Revisá la conexión y probá de nuevo."),
}


def _failure(error: CatalogError) -> JSONResponse:
    status, message = _FAILURES[error.reason]
    return JSONResponse(status_code=status, content={"status": "error", "reason": error.reason, "message": message})


@router.get("/hardware")
async def hardware():
    return {
        "status": "success",
        "hardware": await asyncio.to_thread(_finder.hardware),
        "has_token": bool(os.environ.get("HF_TOKEN")),
    }


@router.get("/huggingface/buscar")
async def search_models(q: str = Query("", max_length=200), limite: int = Query(30, ge=1, le=100)):
    try:
        return {"status": "success", "models": await _finder.search(q.strip(), limite)}
    except CatalogError as e:
        return _failure(e)


@router.get("/huggingface/analizar")
async def analyze_model(
    repo: str = Query(max_length=200), contexto: int = Query(8192, ge=512, le=1_048_576), kv: KvCache = "f16"
):
    try:
        return {"status": "success", **await _finder.analyze(repo.strip(), contexto, kv)}
    except CatalogError as e:
        return _failure(e)
