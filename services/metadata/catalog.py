"""Catálogo Sonarr: copia local, staging remoto y commits breves."""

import asyncio
from collections import OrderedDict
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import time
import re

from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import select

from core.app.catalog_io import catalog_session
from core.app.logger import logger
from core.database.models import Series, TorrentCache
from services.arr.sonarr_client import SonarrClient, SonarrError, request_id
from services.metadata import catalog_store as store

CATALOG_ERRORS = {
    "busy": "Hay otra operación de catálogo activa. Reintenta al terminar.",
    "changed": "Cambió la configuración o el catálogo durante la consulta. Reintenta con el estado actual.",
    "missing": "La ficha local ya no existe. No se ha vuelto a crear.",
    "not_in_library": "La serie no está en Sonarr. Confirma si quieres guardarla solo en KITSUNARR.",
    "storage": "No se pudo confirmar el catálogo. La transacción se ha revertido.",
    "internal": "No se pudo confirmar la operación del catálogo. Revisa su estado antes de reintentar.",
    "limit": "El catálogo supera el límite de esta operación.",
}


# ------------------------------------------------------------
# Divide el título literal por espacios, quitando solo el prefijo generado del
# indexador, no el fansub incrustado ni Season/N. Cada consulta pierde la última
# palabra hasta una. Sin red/SQL; máximo 64 consultas/500 caracteres. Títulos con
# más palabras conservan la consulta completa y los 63 prefijos finales; se evita
# trabajo ilimitado por datos remotos. No produce IDs ni recomendaciones.
# Delega el troceado acotado a title_prefixes, compartido con comparación.
# ------------------------------------------------------------
def candidate_queries(title):
    from services.metadata.identity import title_key, title_prefixes
    if not title_key(title):
        raise ValueError('Falta el nombre del tracker.')
    title = re.sub(r'^\s*\[Union Fansub(?:\s*\|[^\]]+)?\]\s*', '', title, flags=re.IGNORECASE)
    return title_prefixes(title)


# ------------------------------------------------------------
# Busca alias exacto en el índice ligero sin bloquear el loop. Devuelve como
# máximo nueve filas ordenables: la novena señala ambigüedad/overflow. No
# invoca lookup ni cachea los alias en SQLite.
# ------------------------------------------------------------
def exact_library_candidates(library, title, year):
    from services.metadata.identity import rank_candidates, title_key
    key = title_key(title)
    exact = []
    for item in library:
        if year is not None and item.year is not None and year != item.year:
            continue
        if any(title_key(name) == key for name in (item.title, *item.aliases)):
            exact.extend(rank_candidates(title, [item], year=year))
    # Ordena matches exactos antes de aplicar el límite de UI.
    exact.sort(key=lambda item: (-item.score, item.candidate.tvdb_id))
    return exact[:9]


class CatalogError(Exception):
    # ------------------------------------------------------------
    # Expone exclusivamente códigos/textos locales. Sin I/O ni datos remotos;
    # errores desconocidos no revelan SQL, rutas ni credenciales a la API.
    # ------------------------------------------------------------
    def __init__(self, code):
        self.code = code if code in CATALOG_ERRORS else "storage"
        super().__init__(CATALOG_ERRORS[self.code])


# ------------------------------------------------------------
# Ejecuta SQLite fuera del event loop y drena el thread aun con cancelaciones
# repetidas. Devuelve resultado o propaga excepción; no abandona una escritura
# mientras se libera el slot o se apaga la app. Cada función posee su sesión.
# ------------------------------------------------------------
async def database_call(function, *args, **kwargs):
    task = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not task.cancelled():
            task.exception()
        raise
    except SQLAlchemyError:
        raise CatalogError("storage") from None


# ------------------------------------------------------------
# Huella privada de destino/clave, solo comparación en memoria O(1). No persiste
# credenciales ni publica la huella. Se usa para detectar cambios conocidos y
# descartar respuestas de otra configuración.
# ------------------------------------------------------------
def connection_token(credentials):
    return hashlib.sha256("\0".join(credentials).encode()).digest()


class SonarrCatalog:
    # ------------------------------------------------------------
    # Recibe engine del caller y factory inyectable. No abre DB/red al crear;
    # un lock serializa mutaciones por instancia sin colas implícitas ilimitadas.
    # Guarda huellas/fechas y un índice ligero de aliases (5000 IDs/5 min), nunca
    # credenciales ni respuestas HTTP completas. Lock/cola 16 para GET del índice.
    # No persiste hipótesis al crear; lifespan descarta la caché al apagar.
    # ------------------------------------------------------------
    def __init__(self, engine, *, client_factory=SonarrClient):
        self.engine = engine
        self.client_factory = client_factory
        self._lock = asyncio.Lock()
        self._connection = None
        self._library_checked = None
        self._hypothesis_library = {}
        self._hypothesis_connection = None
        self._hypothesis_until = 0
        self._hypothesis_generation = 0
        self._hypothesis_lock = asyncio.Lock()
        self._hypothesis_pending = 0
        self._library_cards = {}
        self._lookup_cards = OrderedDict()

    # ------------------------------------------------------------
    # Reserva operación exclusiva de servicio; llamadas directas concurrentes
    # reciben busy, sin espera ilimitada. El scheduler serializa su cola acotada.
    # Deadline 180 s; drena SQL iniciado antes de liberar incluso al cancelar.
    # No sustituye transacciones SQLite ni exclusión multiproceso.
    # ------------------------------------------------------------
    @asynccontextmanager
    async def _operation(self):
        if self._lock.locked():
            raise CatalogError("busy")
        async with self._lock:
            try:
                async with asyncio.timeout(180):
                    yield
            except TimeoutError:
                raise SonarrError("timeout") from None

    # ------------------------------------------------------------
    # Copia configuración y cinco columnas de guarda antes de red, sin cargar
    # sinopsis/aliases/arte. Full limita a 20.000 maestros; refresh exige PK/fecha
    # iguales al confirmar. recover_only selecciona maestros sin acreditación
    # con vínculos locales listos para revalidar. No escribe ni conserva sesiones;
    # una configuración incompleta produce SonarrError.
    # ------------------------------------------------------------
    def _prepare(self, tvdb_id=None, *, require_linked=False, recover_only=False):
        with catalog_session(self.engine) as session:
            auth = store.credentials(session)
            query = select(Series.tvdb_id, Series.id, Series.metadata_synced_at, Series.origin, Series.sonarr_series_id)
            if tvdb_id is not None:
                query = query.where(Series.tvdb_id == tvdb_id)
            if recover_only:
                confirmed_link = select(TorrentCache.guid).where(
                    TorrentCache.series_id == Series.id,
                    TorrentCache.identification_status == 'ready',
                    TorrentCache.identity_source.in_(('automatic', 'manual')),
                ).correlate(Series).exists()
                query = query.where(Series.origin == 'imported', confirmed_link)
            rows = session.exec(query.limit(20001)).all()
            if len(rows) > 20000:
                raise CatalogError("limit")
            if require_linked and (not rows or session.exec(select(TorrentCache.guid).where(TorrentCache.series_id == rows[0].id).limit(1)).first() is None):
                raise CatalogError("missing")
            baseline = {row.tvdb_id: (row.id, row.metadata_synced_at, row.origin, row.sonarr_series_id) for row in rows}
        return auth, baseline

    # ------------------------------------------------------------
    # Transacción única con FKs: revalida destino/clave y guardas, invalida bindings
    # de otra conexión conocida y aplica staging completo. Un arranque sin
    # huella previa conserva los demás maestros. No hace red; un fallo revierte
    # todo. Refresh no resucita borrados ni pisa una fila cambiada durante HTTP.
    # Ausencia remota conserva datos pero retira acreditación, nunca borra torrents.
    # ------------------------------------------------------------
    def _commit(self, auth, baseline, items, *, full=False, episodes=None, absent=None, require_linked=False):
        token = connection_token(auth)
        with catalog_session(self.engine, write=True) as session:
            if store.credentials(session) != auth:
                raise CatalogError("changed")
            for tvdb_id, expected in baseline.items():
                row = session.exec(select(Series).where(Series.tvdb_id == tvdb_id)).first()
                if row is None or (row.id, row.metadata_synced_at, row.origin, row.sonarr_series_id) != expected:
                    raise CatalogError("changed")
                if require_linked and session.exec(select(TorrentCache.guid).where(TorrentCache.series_id == row.id).limit(1)).first() is None:
                    raise CatalogError("changed")
            for item in items:
                if item.series.tvdb_id not in baseline and session.exec(select(Series.id).where(Series.tvdb_id == item.series.tvdb_id)).first() is not None:
                    raise CatalogError("changed")
            if self._connection not in (None, token):
                store.invalidate_binding(session)
            incoming = {item.series.tvdb_id for item in items}
            if full:
                for tvdb_id in baseline.keys() - incoming:
                    if baseline[tvdb_id][2] == 'sonarr_library':
                        store.invalidate_binding(session, baseline[tvdb_id][0])
            if absent in baseline:
                store.invalidate_binding(session, baseline[absent][0])
            for item in items:
                series_id = store.store_series(session, item, library_absent=absent == item.series.tvdb_id)
                if episodes is not None:
                    store.replace_episodes(session, session.get(Series, series_id), episodes)
        if self._connection != token:
            self._library_checked = None
        self._connection = token

    # ------------------------------------------------------------
    # Lee copia local sin red ni requisito Sonarr; lista paginada o ficha con
    # episodios bajo demanda. Devuelve dicts neutrales; no entrega ORM/sesiones.
    # IDs/límites se validan antes de SQL y errores se convierten por database_call.
    # ------------------------------------------------------------
    async def read(self, tvdb_id=None, *, offset=0, limit=100, episodes=False):
        if tvdb_id is not None:
            tvdb_id = request_id(tvdb_id)
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 200:
            raise CatalogError("limit")
        return await database_call(store.read_catalog, self.engine, tvdb_id, offset=offset, limit=limit, episodes=episodes)

    # ------------------------------------------------------------
    # Actualiza maestros ya guardados desde el índice de Sonarr, sin altas ni
    # episodios. TTL 1 h por conexión; force omite TTL. El baseline excluye
    # cualquier maestro remoto nuevo y un fallo conserva la copia.
    # Despierta normalización local tras commit de scopes, sin crear otra task.
    # ------------------------------------------------------------
    async def sync_library(self, *, force=False):
        async with self._operation():
            auth, baseline = await database_call(self._prepare)
            if not force and self._connection == connection_token(auth) and self._library_checked is not None and time.monotonic() - self._library_checked < 3600:
                return {"success": True, "cached": True}
            async with self.client_factory(*auth) as client:
                await client.get_status()
                items = await client.list_series()
            items = [item for item in items if item.series.tvdb_id in baseline]
            await database_call(self._commit, auth, baseline, items, full=True)
            from core.app.background import wake_worker
            wake_worker('scopes de biblioteca actualizados')
            self._library_checked = time.monotonic()
            return {"success": True, "cached": False, "series_count": len(items)}

    # ------------------------------------------------------------
    # Recupera vínculos locales listos que perdieron acreditación. Consulta una
    # vez la biblioteca Sonarr si hay filas afectadas y escribe únicamente sus
    # coincidencias por TVDB ID mediante _commit. Conserva frescura de episodios
    # según store_series y no raspa ni reidentifica fichas. Un fallo o una
    # eliminación concurrente conservan el estado anterior para el worker.
    # ------------------------------------------------------------
    async def recover_bindings(self):
        async with self._operation():
            auth, baseline = await database_call(self._prepare, recover_only=True)
            if not baseline:
                return
            async with self.client_factory(*auth) as client:
                items = [item for item in await client.list_series() if item.series.tvdb_id in baseline]
            if items:
                await database_call(self._commit, auth, baseline, items)
                logger.info('Acreditación recuperada desde Sonarr | series=%s', len(items),
                    extra={'category': 'METADATA'})

    # ------------------------------------------------------------
    # Copia solo credenciales para hipótesis; evita cargar todo el baseline del
    # catálogo en consultas que no van a escribir maestros. Sin red ni mutación.
    # ------------------------------------------------------------
    def _hypothesis_auth(self):
        with catalog_session(self.engine) as session:
            return store.credentials(session)

    # ------------------------------------------------------------
    # Lee índice ligero de biblioteca, máximo 5000 DTOs/5 min por conexión. Cola 16
    # y lock comparten un único GET; espera/red hasta 15s, sin maestros ni episodios.
    # Revalida credenciales tras red antes de sustituir caché; fallo conserva copia
    # pero no la sirve como éxito. after permite coalescer refreshes concurrentes
    # del mismo miss. Retorna candidatos, token y flag de cache hit.
    # ------------------------------------------------------------
    async def _library_hypotheses(self, *, force=False, after=None):
        from services.metadata.identity import candidate_from_sonarr
        if self._hypothesis_pending >= 16:
            raise CatalogError('busy')
        self._hypothesis_pending += 1
        try:
            async with asyncio.timeout(15):
                async with self._hypothesis_lock:
                    auth = await database_call(self._hypothesis_auth)
                    token = connection_token(auth)
                    refreshed = after is not None and after != self._hypothesis_generation
                    if (not force or refreshed) and self._hypothesis_connection == token and time.monotonic() < self._hypothesis_until:
                        return tuple(self._hypothesis_library.values()), token, True
                    async with self.client_factory(*auth) as client:
                        rows = await client.list_series()
                    if len(rows) > 5000:
                        raise CatalogError('limit')
                    incoming = {}
                    cards = {}
                    for item in rows:
                        if not item.series.in_sonarr_library or item.series.tvdb_id in incoming:
                            raise SonarrError('protocol')
                        incoming[item.series.tvdb_id] = candidate_from_sonarr(item)
                        cards[item.series.tvdb_id] = self._card(item)
                    if connection_token(await database_call(self._hypothesis_auth)) != token:
                        raise CatalogError('changed')
                    self._hypothesis_library = incoming
                    self._library_cards = cards
                    self._hypothesis_connection, self._hypothesis_until = token, time.monotonic() + 300
                    self._hypothesis_generation += 1
                    return tuple(incoming.values()), token, False
        finally:
            self._hypothesis_pending -= 1

    # ------------------------------------------------------------
    # Contexto por ID exclusivamente de biblioteca Sonarr. Si falta en caché,
    # refresca una vez para detectar altas recientes sin esperar TTL. No lookup
    # ni persistencia de maestros/episodios; fuera del lock de escritura del worker.
    # Configuración/cancelación/fallos se propagan y no inventan candidatos.
    # Plazo total 15s; llamadas concurrentes no repiten refresh del mismo miss.
    # ------------------------------------------------------------
    async def query_hypothesis(self, tvdb_id):
        from services.metadata.identity import CandidateSet
        tvdb_id = request_id(tvdb_id)
        async with asyncio.timeout(15):
            generation = self._hypothesis_generation
            rows, token, cached = await self._library_hypotheses()
            item = next((row for row in rows if row.tvdb_id == tvdb_id), None)
            if item is None and cached and generation == self._hypothesis_generation:
                rows, token, _ = await self._library_hypotheses(force=True, after=generation)
                item = next((row for row in rows if row.tvdb_id == tvdb_id), None)
        return CandidateSet((item,) if item else (), (), None, False, token)

    # ------------------------------------------------------------
    # Recupera evidencia de variantes para descartados desde el índice que
    # acaba de acreditar la búsqueda. Sin disco, red ni otra instancia Sonarr.
    # ------------------------------------------------------------
    def library_candidates(self, tvdb_ids, connection):
        if self._hypothesis_connection != connection:
            return ()
        return tuple(self._hypothesis_library[tvdb_id] for tvdb_id in tvdb_ids if tvdb_id in self._hypothesis_library)

    # ------------------------------------------------------------
    # Obtiene candidatos SOLO del índice de biblioteca. Evalúa localmente título
    # completo/prefijos; sin lookup ni peticiones por palabra. Retorna TODOS los
    # recomendados vigentes más los 5 adicionales mejor puntuados, distintos y con
    # evidencia>=0,5; no recomienda IDs por similitud. Excluye rechazos vigentes.
    # Aplica la compatibilidad de cifras/año incluso al recomendado y al padre S00.
    # Mantiene la edición base si el nombre sin año coincide con un homónimo.
    # Guardas de conexión/100 DTOs fallan cerrado. Sin maestros antes de confirmar.
    # Logs por GUID muestran origen, variantes y IDs; database_call evita bloquear
    # loop durante ranking de hasta 5000 series. progressive=False usa solo completo.
    # Un padre con prefijo exacto de un especial puede completar plazas libres;
    # sigue siendo hipótesis, requiere contraste S00 y no cambia recomendaciones.
    # ------------------------------------------------------------
    async def discover_candidates(self, title, *, progressive=False, guid=None,
                                  recommended_ids=(), excluded_ids=()):
        from services.metadata.identity import (
            CandidateSet, compatible_series_title, later_editions_for_shared_title, rank_variants, title_key,
        )
        if not title_key(title):
            raise ValueError('Falta el nombre del tracker.')
        if (len(recommended_ids) > 100 or len(excluded_ids) > 100
                or any(type(value) is not int or value <= 0 for value in (*recommended_ids, *excluded_ids))):
            raise ValueError('IDs de candidatos fuera de límite.')
        recommended, excluded = set(recommended_ids), set(excluded_ids)
        async with self._operation():
            library, token, cached = await self._library_hypotheses()
            excluded.update(later_editions_for_shared_title(title, library))
            selected = tuple(item.model_copy(update={'query_recommended': True}) for item in library
                if item.tvdb_id in recommended and item.tvdb_id not in excluded and compatible_series_title(title, item))
            extras = tuple(item for item in library if item.tvdb_id not in recommended and item.tvdb_id not in excluded)
            ranked, steps = await database_call(rank_variants, title, extras, minimum=.5,
                progressive=progressive, protect_exact=False)
            additions = tuple(row.candidate for row in ranked[:5])
            if progressive and len(additions) < 5:
                from services.metadata.specials import special_subtitle
                included = {item.tvdb_id for item in additions}
                for parent in extras:
                    if (parent.tvdb_id not in included and compatible_series_title(title, parent)
                            and special_subtitle(title, [parent.title, *parent.aliases]) is not None):
                        additions = (*additions, parent)
                        included.add(parent.tvdb_id)
                        logger.info('Hipótesis de especial pendiente de contraste S00 | guid=%s | tvdb=%s',
                            guid or '-', parent.tvdb_id, extra={'category': 'METADATA'})
                        if len(additions) == 5:
                            break
            candidates = (*selected, *additions)
            if len(candidates) > 100:
                raise CatalogError('limit')
            for iteration, step in enumerate(steps, 1):
                logger.debug('Consulta de candidatos en biblioteca | guid=%s | iteracion=%s/%s | titulo=%s | origen=%s | tvdb=%s | similitud=%.1f%%',
                    guid or '-', iteration, len(steps), step.title, 'cache' if cached else 'Sonarr biblioteca',
                    step.candidate_id or 'ninguno', step.score * 100, extra={'category': 'SONARR'})
            logger.info('Candidatos reunidos | guid=%s | recomendados=%s | adicionales=%s/5 | tvdb=%s',
                guid or '-', len(selected), len(additions), ','.join(str(item.tvdb_id) for item in candidates) or 'ninguno',
                extra={'category': 'METADATA'})
            return CandidateSet(candidates, (), None, False, token)

    # ------------------------------------------------------------
    # Consulta por TVDB ID, primero biblioteca y luego lookup autorizado. Copia
    # episodios solo de un ID interno contrastado antes y después. Devuelve DTO
    # y lote, sin SQL, autoalta, ni confundir ausencia con fallo de transporte.
    # ------------------------------------------------------------
    async def _fetch_series(self, auth, tvdb_id, *, episodes, lookup=True, required_season=None, check_status=False):
        async with self.client_factory(*auth) as client:
            if check_status:
                await client.get_status()
            item = await client.get_series_by_tvdb_id(tvdb_id)
            if item is None:
                if not lookup:
                    return None, None
                found = await client.lookup_series(f"tvdb:{tvdb_id}")
                exact = [entry for entry in found if entry.series.tvdb_id == tvdb_id]
                if len(exact) > 1:
                    raise SonarrError("protocol")
                return (exact[0] if exact else None), None
            if not episodes:
                return item, None
            sonarr_id = item.series.sonarr_series_id
            before = await client.get_series(sonarr_id)
            if before.series.tvdb_id != tvdb_id:
                raise SonarrError("protocol")
            if required_season is not None and not any(s.season_number == required_season for s in before.seasons):
                return None, None
            batch = tuple(await client.get_episodes(sonarr_id))
            after = await client.get_series(sonarr_id)
            if after.series.tvdb_id != tvdb_id or any(ep.sonarr_series_id != sonarr_id for ep in batch):
                raise SonarrError("protocol")
            if required_season is not None and not any(s.season_number == required_season for s in after.seasons):
                return None, None
            return after, batch

    # ------------------------------------------------------------
    # Prepara maestro y episodios por ID externo sin materializar nada. Captura
    # baseline SQLite y conexión para invalidar resultados tardíos al escribir.
    # required_season y special_title prueban numeración bajo biblioteca Sonarr.
    # special_work (año, minutos) acredita un especial cuyo título Sonarr escribe de otra
    # forma: exige las dos evidencias y un solo episodio S00 (season_resolution.special_by_work).
    # Con expected_connection, el worker exige catálogo/episodios no vacíos.
    # ------------------------------------------------------------
    async def prepare_series(self, tvdb_id, *, episodes=True, expected_connection=None,
                             required_season=None, special_title=None, special_work=None):
        tvdb_id = request_id(tvdb_id)
        if required_season is not None and (type(required_season) is not int or not 1 <= required_season <= 999):
            raise ValueError('Temporada de contraste inválida.')
        async with self._operation():
            auth, baseline = await database_call(self._prepare, tvdb_id)
            token = connection_token(auth)
            automatic = expected_connection is not None
            if automatic and token != expected_connection:
                raise CatalogError('changed')
            item, batch = await self._fetch_series(auth, tvdb_id, episodes=episodes,
                lookup=not automatic, required_season=required_season)
            if connection_token(await database_call(self._hypothesis_auth)) != token:
                raise CatalogError('changed')
            if item is None or (automatic and (not batch or not item.seasons)):
                return None
            if special_title is not None:
                from services.metadata.specials import matching_specials
                from services.metadata.season_resolution import special_by_work
                rows = [ep.model_dump() for ep in batch or ()]
                if (not matching_specials(special_title, [item.series.title, *item.series.aliases], rows)
                        and (not special_work or None in special_work or special_by_work(special_work, rows) is None)):
                    return None
            return store.StagedSeries(item, batch, baseline.get(tvdb_id), token)

    # ------------------------------------------------------------
    # Serializa la transacción que consume un maestro preparado. El escritor
    # controla vínculo/rollback e invalida otros maestros al detectar un cambio
    # de conexión conocido. Solo el commit exitoso actualiza la huella y
    # despierta a sus dependientes.
    # ------------------------------------------------------------
    async def commit_staged(self, staged, writer, *args, **kwargs):
        async with self._operation():
            saved = await database_call(writer, self.engine, *args, staged=staged,
                invalidate_catalog=self._connection not in (None, staged.connection), **kwargs)
            if saved:
                if self._connection != staged.connection:
                    self._library_checked = None
                self._connection = staged.connection
                from core.app.background import wake_worker
                wake_worker('ficha TVDB vinculada')
            return saved

    # ------------------------------------------------------------
    # Extrae solo datos de tarjeta y referencia de arte validada de un DTO.
    # La referencia y el ID de Sonarr quedan en el servidor; sin I/O ni SQL.
    # ------------------------------------------------------------
    @staticmethod
    def _card(item):
        series = item.series
        return dict(title=series.title, tvdb_id=str(series.tvdb_id), first_aired=series.first_aired,
                    status=series.status, season_count=sum(season.season_number > 0 for season in item.seasons),
                    in_sonarr_library=series.in_sonarr_library,
                    poster=series.poster_url, sonarr_id=series.sonarr_series_id)

    # ------------------------------------------------------------
    # Conserva hasta 128 tarjetas de lookup/preview en RAM cinco minutos,
    # aisladas por conexión. Solo dato necesario para proxy/resultado.
    # ------------------------------------------------------------
    def _remember_card(self, item, connection):
        external = item.series.tvdb_id
        self._lookup_cards[external] = (time.monotonic() + 300, connection, self._card(item))
        self._lookup_cards.move_to_end(external)
        while len(self._lookup_cards) > 128:
            self._lookup_cards.popitem(last=False)

    # ------------------------------------------------------------
    # Lee la tarjeta de una consulta vigente, con prioridad a su snapshot
    # individual sobre el índice ligero. Devuelve None al caducar/cambiar Sonarr.
    # ------------------------------------------------------------
    def _cached_card(self, tvdb_id, connection):
        now = time.monotonic()
        entry = self._lookup_cards.get(tvdb_id)
        if entry and entry[0] > now and entry[1] == connection:
            return entry[2]
        if self._hypothesis_connection == connection and self._hypothesis_until > now:
            return self._library_cards.get(tvdb_id)
        return None

    # ------------------------------------------------------------
    # Proyecta candidatos temporales al selector y a la galería, sin resolver
    # PK ni exponer ubicaciones de arte. Identificadores externos como texto.
    # ------------------------------------------------------------
    def candidate_cards(self, found):
        result = []
        for candidate in found.candidates:
            card = self._cached_card(candidate.tvdb_id, found.connection) or {}
            result.append({**{k: v for k, v in card.items() if k not in ('poster', 'sonarr_id')},
                'tvdb_id': str(candidate.tvdb_id), 'title': candidate.title, 'series_name_original': candidate.title,
                'aliases': candidate.aliases})
        return result

    # ------------------------------------------------------------
    # Construye detalle al vuelo y prepara únicamente la referencia temporal
    # de portada. Sin refrescar maestros, emitir vínculos ni guardar imágenes.
    # ------------------------------------------------------------
    async def preview(self, tvdb_id, *, episodes=True):
        staged = await self.prepare_series(tvdb_id, episodes=episodes)
        if staged is None:
            raise SonarrError('not_found')
        self._remember_card(staged.item, staged.connection)
        item = staged.item
        series = item.series.model_dump(exclude={'poster_url', 'banner_url', 'sonarr_series_id'})
        series['folder'] = item.folder
        series['season_aliases'] = [scope.model_dump() for scope in item.season_aliases]
        series['seasons'] = [season.model_dump(exclude={'poster_url'}) for season in item.seasons]
        series['episodes'] = [ep.model_dump(exclude={'sonarr_series_id', 'sonarr_episode_id'})
                              for ep in staged.episodes or ()]
        return {'success': True, 'series': series, 'saved': staged.baseline is not None}

    # ------------------------------------------------------------
    # Sirve portada de referencia temporal solo para la configuración que la
    # produjo, con cliente validado y sin persistir bytes. Ausencia da logo.
    # ------------------------------------------------------------
    async def preview_poster(self, tvdb_id):
        auth = await database_call(self._hypothesis_auth)
        token = connection_token(auth)
        card = self._cached_card(tvdb_id, token)
        if not card or not card['poster']:
            return None
        async with self.client_factory(*auth) as client:
            image = await client.get_artwork(card['poster'], expected_series_id=card['sonarr_id'])
        if connection_token(await database_call(self._hypothesis_auth)) == token:
            return image
        return None

    # ------------------------------------------------------------
    # Busca candidatos manuales sin alta SQLite. Alias exacto vigente primero,
    # lookup textual si falta. Devuelve hasta ocho DTOs con overflow explícito;
    # solo sus tarjetas efímeras se retienen para portada. Falla si cambia Sonarr.
    # ------------------------------------------------------------
    async def find_candidates(self, title, *, year=None, prefer_exact=False):
        from services.metadata.identity import (CandidateSet, candidate_from_sonarr,
            obvious_identity, rank_candidates, title_key)
        rank_candidates(title, [], year=year)
        if not title_key(title):
            raise ValueError("Falta un título de identificación válido.")
        async with self._operation():
            library, token, _ = await self._library_hypotheses()
            ranked = await database_call(exact_library_candidates, library, title, year)
            if not ranked:
                auth = await database_call(self._hypothesis_auth)
                if connection_token(auth) != token:
                    raise CatalogError('changed')
                async with self.client_factory(*auth) as client:
                    found = await client.lookup_series(title)
                if connection_token(await database_call(self._hypothesis_auth)) != token:
                    raise CatalogError('changed')
                ranked = await database_call(rank_candidates, title,
                    [candidate_from_sonarr(item) for item in found], year=year)
                ranked = [row for row in ranked if not row.year_conflict and row.score >= 0.5]
                if prefer_exact and any(row.exact for row in ranked):
                    ranked = [row for row in ranked if row.exact]
                ids = {row.candidate.tvdb_id for row in ranked[:8]}
                for item in found:
                    if item.series.tvdb_id in ids:
                        self._remember_card(item, token)
            overflow = len(ranked) > 8
            if connection_token(await database_call(self._hypothesis_auth)) != token:
                raise CatalogError('changed')
            candidates = tuple(row.candidate for row in ranked[:8])
            return CandidateSet(candidates, (), None if overflow else obvious_identity(ranked), overflow, token)

    # ------------------------------------------------------------
    # Resuelve ID EXTERNO: copia fresca (24 h; episodios 6 h) → biblioteca →
    # lookup tvdb:ID. No hace autoalta. require_existing protege refresh manual.
    # Episodios solo biblioteca: GET ficha antes/después acredita pertenencia,
    # incluso ante lista vacía. Fallo conserva copia y devuelve stale+error seguro;
    # no confunde caché vieja con éxito remoto ni error con ausencia confirmada.
    # require_linked (False por defecto) exige fichas vinculadas: revalida vínculo antes
    # y después de red sin asignar ni modificar decisiones de torrents.
    # Actualización de episodios despierta fase local después del commit.
    # ------------------------------------------------------------
    async def resolve(self, tvdb_id, *, force=False, episodes=False, require_existing=False,
                      require_linked=False, library_only=False):
        tvdb_id = request_id(tvdb_id)
        async with self._operation():
            previous = await self.read(tvdb_id, episodes=episodes)
            if require_existing and previous is None:
                raise CatalogError("missing")
            try:
                auth, baseline = await database_call(self._prepare, tvdb_id, require_linked=require_linked)
                now = datetime.now(timezone.utc).replace(tzinfo=None)
                metadata_at = previous.get("metadata_synced_at") if previous else None
                episodes_at = previous.get("episodes_synced_at") if previous else None
                if not force and self._connection == connection_token(auth) and metadata_at and timedelta(0) <= now - metadata_at < timedelta(hours=24) and (not episodes or previous["origin"] == "sonarr_lookup" or (episodes_at and timedelta(0) <= now - episodes_at < timedelta(hours=6))):
                    return {"success": True, "cached": True, "stale": False, "series": previous,
                            "episodes_available": previous["origin"] == "sonarr_library"}
                item, batch = await self._fetch_series(auth, tvdb_id, episodes=episodes,
                    lookup=not library_only, check_status=True)
                if library_only and item is None:
                    raise CatalogError('not_in_library')
                missing_library = item is None or not item.series.in_sonarr_library
                await database_call(self._commit, auth, baseline, [item] if item else [], episodes=batch, absent=tvdb_id if missing_library else None, require_linked=require_linked)
                if batch is not None:
                    from core.app.background import wake_worker
                    wake_worker('catálogo de episodios actualizado')
                current = await self.read(tvdb_id, episodes=episodes)
                return {"success": item is not None, "cached": False, "stale": item is None,
                        "code": None if item else "not_found", "series": current,
                        "episodes_available": bool(item and not missing_library)}
            except (SonarrError, CatalogError) as error:
                if previous is None or isinstance(error, CatalogError):
                    raise
                return {"success": False, "cached": True, "stale": True, "code": error.code,
                        "error": str(error), "series": previous}

    # ------------------------------------------------------------
    # Lee el impacto de una selección o confirma el borrado indivisible. Recibe
    # IDs externos validados por API; serializa el commit con refresh/vínculos.
    # La huella evita borrar fichas que el usuario no vio en la confirmación.
    # ------------------------------------------------------------
    async def delete(self, tvdb_ids, *, revision=None):
        async with self._operation():
            return await database_call(self._delete, tvdb_ids, revision)

    # ------------------------------------------------------------
    # Ejecuta lectura de impacto o transacción FK de borrado, fuera del loop.
    # No realiza red ni manipula archivos; conflicto revierte toda la selección.
    # ------------------------------------------------------------
    def _delete(self, tvdb_ids, revision):
        with catalog_session(self.engine, write=revision is not None) as session:
            if revision is None:
                return store.series_deletion_impact(session, tvdb_ids)
            return store.delete_series_group(session, tvdb_ids, revision)
