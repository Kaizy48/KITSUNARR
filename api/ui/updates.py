from fastapi import APIRouter, Response

from services.updates.github_updates import get_update_status


router = APIRouter(prefix="/api/ui/updates", tags=["UI Updates"])


# ------------------------------------------------------------
# Expone a la WebUI el snapshot main/develop ya cacheado por el backend. No
# recibe parámetros, devuelve identidad local y avisos remotos seguros; puede
# realizar la consulta pública acotada a GitHub a través de get_update_status y
# marca la respuesta no-store para que cada navegación consulte el caché común.
# Los fallos remotos se representan como unavailable/stale, no como secretos.
# ------------------------------------------------------------
@router.get("")
async def get_updates(response: Response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return await get_update_status()
