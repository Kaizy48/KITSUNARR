from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from core.database.engine import engine
from core.database.models import TorrentCache
from core.database.models import Series, TorrentSeriesCandidate, TorrentCandidatePool
from api.ui.catalog import runtime, execute
from services.arr.sonarr_client import SonarrError
from services.metadata.catalog import database_call, connection_token
from services.metadata.catalog_store import credentials
from services.metadata.identity_store import prepare_identity, commit_manual_link
from services.metadata.presentation import series_projection


router = APIRouter(prefix="/api/ui", tags=["UI identity"])

# ------------------------------------------------------------
# Datos usados para vincular manualmente una ficha torrent con una
# serie concreta de TheTVDB.
# ------------------------------------------------------------
class LinkTvdbForm(BaseModel):
    tvdb_id: int = Field(ge=1, le=2**31 - 1)


# ------------------------------------------------------------
# Devuelve hasta 500 maestros Sonarr acreditados para el selector, sin red ni
# escritura. DTO compatible, sin tablas duplicadas ni acreditar importados.
# ------------------------------------------------------------
@router.get("/tvdb/local_candidates")
async def get_local_candidates():
    with Session(engine) as session:
        shows = session.exec(select(Series).where(Series.origin != "imported",
            Series.identity_verified_at.is_not(None)).order_by(Series.title).limit(500)).all()
        return {"success": True, "results": [series_projection(session, row) for row in shows]}

# ------------------------------------------------------------
# Devuelve hasta ocho sugerencias del vínculo y del pool mínimo vigente. Ignora
# hipótesis rechazadas, importadas u obsoletas sin crear maestros ni hacer red.
# ------------------------------------------------------------
@router.get("/torrent/{guid}/candidates")
async def get_torrent_candidates(guid: str):
    with Session(engine) as session:
        row = session.get(TorrentCache, guid)
        if row is None:
            return {"success": False, "results": []}
        candidates = session.exec(select(Series).join(TorrentSeriesCandidate).where(
            TorrentSeriesCandidate.torrent_guid == guid,
            TorrentSeriesCandidate.input_revision == row.identity_input_revision,
            Series.origin != "imported", Series.identity_verified_at.is_not(None)).limit(8)).all()
        results = {item.tvdb_id: series_projection(session, item) for item in candidates}
        pool = session.get(TorrentCandidatePool, guid)
        if pool and pool.input_revision == row.identity_input_revision:
            try:
                token = connection_token(credentials(session)).hex()
            except SonarrError:
                token = None
            if token is not None and token == pool.connection:
                for item in pool.candidates:
                    identifier = item['tvdb_id']
                    if identifier not in pool.rejected and identifier not in results:
                        results[identifier] = {'tvdb_id': str(identifier), 'series_name_original': item['title']}
        return {"success": True, "results": list(results.values())[:8]}

# ------------------------------------------------------------
# Selector neutral: busca mediante Sonarr, nunca SDK TVDB. Supervisor
# acotado comparte catálogo y devuelve errores cerrados. Respuesta efímera
# limitada a ocho candidatos; no modifica torrents ni maestros.
# Rechaza texto vacío/sin letras o números antes de tocar Sonarr o SQL.
# ------------------------------------------------------------
@router.get("/catalog/candidates")
async def remote_search_candidates(request: Request, response: Response, q: str = Query(min_length=1, max_length=500)):
    from services.metadata.identity import title_key
    if not title_key(q):
        response.status_code = 422
        return {'success': False, 'code': 'invalid', 'error': 'Escribe un nombre o ID externo válido.'}
    catalog, tasks = runtime(request)
    # ------------------------------------------------------------
    # Proyecta los resultados de Sonarr sin depender de IDs locales. Devuelve
    # candidatos/overflow; errores se traducen en execute sin guardar datos.
    # ------------------------------------------------------------
    async def operation():
        found = await catalog.find_candidates(q)
        return {"success": True, "results": catalog.candidate_cards(found), "overflow": found.overflow}
    return await execute(tasks, ("candidates", q), operation, response)







# ------------------------------------------------------------
# Vincula manualmente por ID externo tras acreditar con Sonarr GET-only. Revisa
# snapshot/conexión al confirmar; propiedad manual independiente, sin doble
# escritura ni tareas TVDB. Supervisor acota/cierra; fallo conserva decisión previa.
# ------------------------------------------------------------
@router.post("/torrent/{guid}/link_tvdb")
async def manual_link_tvdb(guid: str, data: LinkTvdbForm, request: Request, response: Response):
    catalog, tasks = runtime(request)
    # ------------------------------------------------------------
    # Captura revisión y prepara ficha sin escribir antes de commit_manual_link.
    # Devuelve acuse seguro; solo un vínculo confirmado materializa el maestro.
    # ------------------------------------------------------------
    async def operation():
        snapshot = await database_call(prepare_identity, catalog.engine, guid)
        if snapshot is None:
            return {"success": False, "error": "Ficha no encontrada."}
        staged = await catalog.prepare_series(data.tvdb_id)
        if staged is None:
            raise SonarrError('not_found')
        changed = await catalog.commit_staged(staged, commit_manual_link, snapshot, data.tvdb_id)
        return {"success": changed, "error": None if changed else "La ficha cambió; recarga antes de vincular."}
    return await execute(tasks, ("manual-link", guid, data.tvdb_id), operation, response)
