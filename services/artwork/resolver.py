"""Resolución neutral: Sonarr → tracker → logo."""

import asyncio
from dataclasses import dataclass
import hashlib
import json
from urllib.parse import urlsplit

from sqlmodel import select
from core.app.catalog_io import catalog_session
from core.app.encrypt import decrypt_secret
from core.app.logger import logger
from core.database.models import SystemConfig, IndexerConfig, RecentUpload, TorrentCache, Series, Season
from services.arr.sonarr_client import SonarrClient, SonarrError, media_cover_path
from services.artwork.cache import ArtworkCache
from services.artwork.images import fetch_tracker_image, tracker_url
from services.metadata.catalog import database_call
from services.metadata.catalog_store import credentials

MODES = ('requests', 'cache', 'download')


@dataclass(frozen=True)
class Candidate:
    provider: str
    reference: str
    specific: bool = False
    sonarr_id: int | None = None
    tvdb_id: int | None = None


@dataclass(frozen=True)
class Plan:
    mode: str
    candidates: tuple[Candidate, ...]
    auth: tuple[str, str] | None = None
    cookie: str = ''


# ------------------------------------------------------------
# Lee política sin HTTP; sin fila usa caché sin disco. Configuración desconocida
# falla a requests conservador. No migra/crea configuración ni toca secretos.
# ------------------------------------------------------------
def read_mode(engine):
    with catalog_session(engine) as session:
        value = session.exec(select(SystemConfig.artwork_mode)).first()
        return value if value in MODES else 'cache' if value is None else 'requests'


# ------------------------------------------------------------
# Guarda política validada en singleton existente con commit atómico; no borra
# archivos ni altera identidad/proveedores. Devuelve bool si existe configuración.
# Caller invalida RAM tras guardar; sin migración ni acceso a servicios remotos.
# ------------------------------------------------------------
def save_mode(engine, mode):
    if mode not in MODES:
        raise ValueError('Modo de imágenes no válido')
    with catalog_session(engine, write=True) as session:
        row = session.exec(select(SystemConfig)).first()
        if row is None:
            return False
        row.artwork_mode = mode
        session.add(row)
    return True


# ------------------------------------------------------------
# Construye candidatos desde DB, nunca desde URL del usuario. Torrent exige
# identidad ready y maestro acreditado para arte Sonarr; -1 usa general, S00
# específico. Serie sin torrent usa hasta 32 pósters vinculados ordenados por GUID
# y el primero válido. Sonarr específico antes de general, nunca una temporada
# ajena. Solo utiliza referencias Sonarr/tracker acreditadas por el snapshot.
# Una ficha que no está en la biblioteca usa la portada guardada en las últimas subidas.
# Cierra SQL antes HTTP y revalida el plan después.
# ------------------------------------------------------------
def read_plan(engine, *, guid=None, tvdb_id=None, kind='poster', season=None):
    with catalog_session(engine) as session:
        config = session.exec(select(SystemConfig)).first()
        mode = config.artwork_mode if config and config.artwork_mode in MODES else 'cache'
        torrent = session.get(TorrentCache, guid) if guid else None
        upload = None
        if guid and torrent is None:
            upload = session.exec(select(RecentUpload).where(RecentUpload.guid == guid)).first()
            if upload is None or not upload.snapshot:
                return Plan(mode, ())
        series = None
        if torrent is not None:
            if torrent.series_id and torrent.identification_status == 'ready':
                series = session.get(Series, torrent.series_id)
            season = torrent.parsed_season if torrent.normalization_status == 'ready' or torrent.normalization_source == 'manual' else -1
        elif tvdb_id is not None:
            series = session.exec(select(Series).where(Series.tvdb_id == tvdb_id)).first()
        accredited = bool(series and series.origin != 'imported' and series.identity_verified_at)
        try:
            auth = credentials(session) if accredited else None
        except SonarrError:
            auth = None
        candidates = []
        if auth:
            references = []
            if kind == 'poster' and season is not None and season >= 0:
                row = session.get(Season, (series.id, season))
                if row and row.poster_url:
                    references.append((row.poster_url, True))
            if kind == 'banner' and series.banner_url:
                references.append((series.banner_url, False))
            references.append((series.poster_url, False))
            if series.sonarr_series_id:
                prefix = urlsplit(auth[0]).path
                # Las portadas generales están documentadas en MediaCoverService.
                if kind == 'banner' and not series.banner_url:
                    references.insert(0, (f'{prefix}/MediaCover/{series.sonarr_series_id}/banner.jpg', False))
                references.append((f'{prefix}/MediaCover/{series.sonarr_series_id}/poster.jpg', False))
            seen = set()
            for reference, specific in references:
                try:
                    path = media_cover_path(auth[0], reference, series.sonarr_series_id)
                except SonarrError:
                    continue
                if path not in seen:
                    seen.add(path)
                    candidates.append(Candidate('sonarr', reference, specific, series.sonarr_series_id, series.tvdb_id))
        sources = [(torrent.poster_url, torrent.indexer)] if torrent else []
        if upload is not None:
            sources = [(upload.snapshot.get('poster_url'), upload.identifier)]
        if torrent is None and accredited:
            sources = session.exec(select(TorrentCache.poster_url, TorrentCache.indexer).where(
                TorrentCache.series_id == series.id, TorrentCache.identification_status == 'ready',
                TorrentCache.poster_url.is_not(None)).order_by(TorrentCache.guid).limit(32)).all()
        for source, indexer in sources:
            valid = tracker_url(source) if indexer == 'unionfansub' else None
            if valid:
                candidates.append(Candidate('tracker', valid))
                break
        cookie = ''
        if any(item.provider == 'tracker' for item in candidates):
            indexer = session.get(IndexerConfig, 'unionfansub')
            cookie = decrypt_secret(indexer.cookie_string) if indexer and indexer.cookie_string else ''
        return Plan(mode, tuple(candidates), auth, cookie)


class ArtworkResolver:
    # ------------------------------------------------------------
    # Instancia propiedad del lifespan; engine y DATA explícitos. Factories
    # inyectables para pruebas sin red. No abre DB/disco/HTTP al construir.
    # ------------------------------------------------------------
    def __init__(self, engine, data_dir, *, sonarr_factory=SonarrClient, tracker_fetch=fetch_tracker_image):
        self.engine = engine
        self.cache = ArtworkCache(data_dir)
        self.sonarr_factory = sonarr_factory
        self.tracker_fetch = tracker_fetch

    # ------------------------------------------------------------
    # Resuelve una imagen bajo deadline 30s y fallback por fallo real. Revalida
    # el plan tras I/O contra borrado/desvínculo/configuración. Claves incluyen
    # fuente y huella de credencial para no mezclar instancias. Devuelve
    # (Image, provider, específica, modo) o None/logo; no guarda fallback como
    # éxito. Cancelación se propaga, sin tasks propias ni HTTP con Session viva.
    # ------------------------------------------------------------
    async def resolve(self, **target):
        plan = await database_call(read_plan, self.engine, **target)
        try:
            async with asyncio.timeout(30):
                for candidate in plan.candidates:
                    secret = plan.auth if candidate.provider == 'sonarr' else plan.cookie if candidate.provider == 'tracker' else None
                    key = hashlib.sha256(json.dumps((plan.mode, candidate.provider, candidate.reference, candidate.sonarr_id, candidate.tvdb_id, secret), ensure_ascii=True).encode()).hexdigest()
                    # --------------------------------------------------------
                    # Fetch de candidato actual con credencial de su origen;
                    # cache.get espera loader antes de pasar al próximo candidato.
                    # Revalida ID externo antes de imagen para detectar ID local
                    # reciclado/configuración Sonarr aún no reconciliada por el catálogo.
                    # --------------------------------------------------------
                    async def load():
                        try:
                            if candidate.provider == 'sonarr':
                                async with self.sonarr_factory(*plan.auth) as client:
                                    if candidate.sonarr_id is not None:
                                        current = await client.get_series(candidate.sonarr_id)
                                        if current.series.tvdb_id != candidate.tvdb_id:
                                            return None
                                    return await client.get_artwork(candidate.reference, expected_series_id=candidate.sonarr_id)
                            return await self.tracker_fetch(candidate.reference, plan.cookie)
                        except SonarrError as error:
                            logger.debug('Artwork Sonarr no disponible | motivo=%s', error.code, extra={'category': 'ARTWORK'})
                            return None
                    image = await self.cache.get(key, plan.mode, load)
                    if image is not None:
                        current = await database_call(read_plan, self.engine, **target)
                        if current != plan:
                            return None
                        return image, candidate.provider, candidate.specific, plan.mode
        except TimeoutError:
            logger.debug('Artwork agotó el presupuesto de petición', extra={'category': 'ARTWORK'})
        return None
