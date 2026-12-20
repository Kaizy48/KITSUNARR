"""Equivalencias locales verificadas del foro, con procedencia invalidable."""

import hashlib
import json
import re
from sqlmodel import select

from core.app.catalog_io import catalog_session
from core.app.indexers.forum import reference_id
from core.app.logger import logger
from core.database.models import (TorrentCache, TorrentForumEvidence, Series, Season,
                                  SeriesSeasonAlias, Episode)
from core.database.catalog import apply_identity_decision, apply_normalization_decision
from services.metadata.contracts import IdentityDecision, NormalizationDecision
from services.metadata.normalization import normalize_release, release_title
from services.metadata.season_resolution import (resolve_season, alias_seasons, video_evidence, season_blocks,
                                                 forum_work_year, forum_single_work)


# ------------------------------------------------------------
# Hash determinista solo de datos locales, sin persistir textos duplicados ni
# secretos. Admite fechas/DTOs ya controlados por SQLite; no I/O.
# ------------------------------------------------------------
def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


# ------------------------------------------------------------
# Separa inputs remotos/manuales de decisiones derivadas. decision=True incluye
# identidad/temporada del ancla para invalidar dependientes tras una edición.
# No incluye frescura/semillas ni revisión de hipótesis: una recomendación nueva
# sin cambio real de inputs/decisión no invalida una equivalencia ya acreditada.
# ------------------------------------------------------------
def row_token(row, *, decision=False):
    values = [row.original_title, row.description,
              row.description_override, row.file_entries_json, observation(row)]
    if decision:
        values += [row.series_id, row.identification_status, row.identity_source,
                   row.parsed_season, row.normalization_status, row.normalization_source]
    return digest(values)


# ------------------------------------------------------------
# Lee observación acotada del primer post y acredita pertenencia del GUID.
# Imported no acredita relaciones; URLs se regeneran contra host/path exactos.
# JSON corrupto/ayuda/hilo ajeno devuelven None sin reflejar datos remotos.
# ------------------------------------------------------------
def observation(row):
    if (row.identity_source == 'imported' or not row.guid.startswith('UNF-')
            or not row.tracker_metadata_json or len(row.tracker_metadata_json) > 2 * 1024 * 1024):
        return None
    try:
        data = json.loads(row.tracker_metadata_json).get('forum')
        if not isinstance(data, dict) or data.get('verified') is not True:
            return None
        tid = reference_id(data.get('url'), base='https://foro.unionfansub.com/',
            host='foro.unionfansub.com', path='/showthread.php', parameter='tid')
        ids, edges = data.get('torrent_ids'), data.get('relations')
        if (not tid or not isinstance(ids, list) or len(ids) > 20 or int(row.guid[4:]) not in ids
                or not isinstance(edges, list) or len(edges) > 100):
            return None
        return dict(data, thread_id=tid)
    except (ValueError, TypeError, AttributeError, RecursionError):
        return None


# ------------------------------------------------------------
# Copia catálogo acreditado y produce huella de CONTENIDO. Refrescar timestamps
# idénticos no invalida evidencia; importar/retirar Sonarr sí. Sesión del caller,
# sin red/commit. Límite 20k episodios/200 scopes falla cerrado.
# ------------------------------------------------------------
def catalog_evidence(session, series_id):
    if series_id is None:
        return None
    series = session.get(Series, series_id)
    if not series or series.origin != 'sonarr_library' or not series.identity_verified_at or not series.episodes_synced_at:
        return None
    seasons = list(session.exec(select(Season.season_number).where(Season.series_id == series_id).order_by(Season.season_number)))
    episodes = [row.model_dump() for row in session.exec(select(Episode).where(
        Episode.series_id == series_id).order_by(Episode.season_number, Episode.episode_number).limit(20001))]
    aliases = [row.model_dump() for row in session.exec(select(SeriesSeasonAlias).where(
        SeriesSeasonAlias.series_id == series_id).order_by(SeriesSeasonAlias.position).limit(201))]
    if not episodes or len(episodes) > 20000 or len(aliases) > 200:
        return None
    from services.metadata.catalog_store import with_special_minutes
    with_special_minutes(session, series_id, episodes)
    token = digest([series.tvdb_id, series.sonarr_series_id, series.first_aired, seasons, episodes, aliases])
    return series, seasons, episodes, aliases, token


# ------------------------------------------------------------
# Valida procedencia de decisión derivada incluyendo cadenas≤16 sin ciclos.
# No escribe ni hace red; una ancla borrada/editada/retirada deja de acreditar
# inmediatamente la presentación. Mismo hilo derivado por fecha usa token de
# inputs, evitando autorreferencia de la propia decisión.
# Un ancla sin cobertura de vídeo ya no acredita derivados previamente guardados, ni un
# especial del mismo hilo: cada torrent del hilo puede ser un especial distinto.
# ------------------------------------------------------------
def valid_evidence(session, row, visited=()):
    record = session.get(TorrentForumEvidence, row.guid)
    if record is None:
        return True
    if row.guid in visited or len(visited) >= 16 or record.target_token != row_token(row):
        return False
    catalog = catalog_evidence(session, record.series_id)
    if catalog is None or catalog[-1] != record.catalog_token or row.series_id != record.series_id:
        return False
    if record.reason == 'foro_fecha_y_secuela_scoped':
        observed = observation(row)
        return bool(record.anchor_guid == row.guid and record.source_token == row_token(row)
            and observed and dated_first_season(row, observed, catalog, session) == record.season_number)
    if record.reason == 'foro_secuela_por_bloques':
        observed = observation(row)
        found = sequel_block(session, row, observed, catalog, (*visited, row.guid)) if observed else None
        return bool(found and found[0].guid == record.anchor_guid and found[1][0] == record.season_number
            and record.source_token == row_token(found[0], decision=True))
    if record.season_number == 0 and record.reason == 'mismo_hilo':
        return False
    anchor = session.get(TorrentCache, record.anchor_guid) if record.anchor_guid else None
    return bool(anchor and anchor.guid != row.guid and anchor.identification_status == 'ready'
        and anchor.series_id == record.series_id and anchor.normalization_status == 'ready'
        and anchor.parsed_season == record.season_number and record.source_token == row_token(anchor, decision=True)
        and anchor_video_coverage(anchor, catalog)
        and valid_evidence(session, anchor, (*visited, row.guid)))


# ------------------------------------------------------------
# Detecta equivalencia del mismo hilo u OtrosFansubs entre DOSposts verificados;
# secuelas/precuelas nunca son equivalencia. Retorna causa o None; sin I/O.
# ------------------------------------------------------------
def equivalent(source, target):
    if source['thread_id'] == target['thread_id']:
        return 'mismo_hilo'
    for left, right in ((source, target), (target, source)):
        if any(isinstance(edge, dict) and edge.get('kind') == 'otros fansubs'
               and edge.get('thread_id') == right['thread_id'] for edge in left['relations']):
            return 'otros_fansubs'
    return None


# ------------------------------------------------------------
# Archivos observados estrictos y acotados. No abre multimedia; inválidos fallan
# antes de tomar decisiones. Ausencia se mantiene desconocida.
# ------------------------------------------------------------
def files_for(row):
    if row.file_entries_json is None:
        return None
    if len(row.file_entries_json) > 2 * 1024 * 1024:
        raise ValueError('Archivos fuera de contrato.')
    from core.app.catalog_format import strict_loads
    return strict_loads(row.file_entries_json.encode('utf-8'))


# ------------------------------------------------------------
# S01 requiere evidencia positiva: año de obra=estreno Sonarr, cantidad, secuela
# scoped inequívoca a S02 y ausencia de conflicto/partes. No usa fecha de subida ni
# ausencia de precuela como prueba única. Una precuela solo deja de ser conflicto
# si su hilo observado y catalogado acredita un especial S00 del mismo padre.
# Sesión opcional para esa lectura local; sin red ni escrituras.
# ------------------------------------------------------------
def dated_first_season(row, observed, catalog, session=None):
    series, seasons, episodes, aliases, _ = catalog
    if not series.first_aired or observed.get('work_year') != series.first_aired.year:
        return None
    for edge in observed['relations']:
        if isinstance(edge, dict) and edge.get('kind') == 'precuela':
            if session is None or not prequel_is_special(session, edge, catalog):
                return None
    title = row.original_title or row.tracker_title or ''
    if re.search(r'\b(?:part(?:e)?|cour)\s*[0-9ivx]+\b', title, re.I):
        return None
    scopes = set()
    for edge in observed['relations']:
        if isinstance(edge, dict) and edge.get('kind') == 'secuela' and isinstance(edge.get('title'), str):
            scopes.update(alias_seasons(edge['title'], aliases, set(seasons), episodes))
    count = sum(ep['season_number'] == 1 and ep['episode_number'] > 0 for ep in episodes)
    return 1 if scopes == {2} and observed.get('episode_count') == count and count > 0 else None


# ------------------------------------------------------------
# Distingue una precuela narrativa especial de una temporada anterior mediante
# hilos ya observados del mismo ID y episodios S00 Sonarr. No traduce ni infiere
# por ausencia/arista sola. Límite 20 fichas; una observación distinta no acredita.
# ------------------------------------------------------------
def prequel_is_special(session, edge, catalog):
    from services.metadata.specials import matching_specials
    series, _, episodes, _, _ = catalog
    tid = edge.get('thread_id')
    if type(tid) is not int or not 0 < tid <= 2**31 - 1:
        return False
    url = f'https://foro.unionfansub.com/showthread.php?tid={tid}'
    for linked in session.exec(select(TorrentCache).where(TorrentCache.forum_url == url).limit(20)):
        seen = observation(linked)
        if (seen and seen['thread_id'] == tid and seen.get('episode_count') == 1
                and matching_specials(seen.get('title') or '', [series.title, *series.aliases], episodes)):
            return True
    return False


# ------------------------------------------------------------
# Bloques de emisión de la serie en orden: por cada temporada normal (1, 2, …)
# sus partes según finaleType (season_blocks). Cada bloque es (temporada, primer
# episodio, último episodio, nº de episodios); primer/último son None cuando la
# temporada no tiene partes, igual que covered_episode_start/end de una ficha que
# cubre la temporada completa. Puro. La usa sequel_block.
# ------------------------------------------------------------
def series_blocks(seasons, episodes):
    ordered = []
    for number in sorted(value for value in seasons if value > 0):
        blocks = season_blocks(number, episodes)
        if len(blocks) == 1:
            ordered.append((number, None, None, len(blocks[0])))
        else:
            ordered.extend((number, block[0]['episode_number'], block[-1]['episode_number'], len(block))
                           for block in blocks)
    return ordered


# ------------------------------------------------------------
# Árbol de relaciones del foro, solo para la temporada: si el hilo de la ficha
# tiene UNA precuela y en ese hilo hay una ficha ya acreditada (misma serie,
# temporada decidida, cobertura de vídeo propia y evidencia válida) cuyo hilo
# tiene UNA secuela que es este hilo (o la versión de otro fansub enlazada
# como «otros fansubs»), la ficha ocupa el bloque de Sonarr
# siguiente al del ancla. Ese bloque puede ser una parte de la misma temporada
# (el foro llama «secuela» a las partes) o la temporada siguiente.
# Se abstiene ante ramas (varias precuelas o secuelas, típico de películas y
# OVAs intercaladas), ante anclas en desacuerdo, ante un hilo de un solo
# episodio y si el nº de episodios del foro no coincide con el del bloque.
# La cadena avanza de hilo en hilo: cada ficha acreditada así sirve de ancla a
# su secuela (related_guids incluye los hilos de secuela).
# Devuelve (ancla, bloque) o None. Sesión del caller, sin escrituras ni red.
# Usa: observation, valid_evidence, anchor_video_coverage, catalog_evidence y
# series_blocks. La usan: apply_forum y valid_evidence.
# ------------------------------------------------------------
def sequel_block(session, row, observed, catalog, visited=()):
    if catalog is None or row.series_id is None:
        return None
    # Hilo único de las relaciones de un tipo (precuela o secuela), o None si hay
    # varios, ninguno o un id no entero. Pura; solo la usa sequel_block.
    def single(edges, kind):
        found = {edge.get('thread_id') for edge in edges if isinstance(edge, dict) and edge.get('kind') == kind}
        return next(iter(found)) if len(found) == 1 and type(next(iter(found))) is int else None
    prequel = single(observed['relations'], 'precuela')
    # La secuela del ancla puede ser la versión de otro fansub de este mismo hilo.
    targets = {observed['thread_id']} | {edge.get('thread_id') for edge in observed['relations']
        if isinstance(edge, dict) and edge.get('kind') == 'otros fansubs'}
    count = observed.get('episode_count')
    if prequel is None or type(count) is not int or count < 2 or len(visited) >= 16:
        return None
    blocks = series_blocks(catalog[1], catalog[2])
    url = f'https://foro.unionfansub.com/showthread.php?tid={prequel}'
    choices = {}
    for anchor in session.exec(select(TorrentCache).where(TorrentCache.forum_url == url,
            TorrentCache.series_id == row.series_id, TorrentCache.identification_status == 'ready',
            TorrentCache.normalization_status == 'ready', TorrentCache.parsed_season > 0)
            .order_by(TorrentCache.guid).limit(50)):
        if anchor.guid == row.guid or anchor.guid in visited:
            continue
        source = observation(anchor)
        if (not source or source['thread_id'] != prequel
                or single(source['relations'], 'secuela') not in targets):
            continue
        if not valid_evidence(session, anchor, visited) or not anchor_video_coverage(anchor, catalog):
            continue
        start, end = anchor.covered_episode_start, anchor.covered_episode_end
        index = None
        for position, block in enumerate(blocks):
            if block[0] != anchor.parsed_season:
                continue
            if (start, end) == block[1:3] or (start is None and end is None):
                index = position  # sin rango: la temporada completa acaba en su último bloque
        if index is None or index + 1 >= len(blocks):
            return None
        choices.setdefault(blocks[index + 1], anchor)
    if len(choices) != 1:
        return None
    block, anchor = next(iter(choices.items()))
    return (anchor, block) if block[3] == count else None


# ------------------------------------------------------------
# Una ficha es ancla de temporada solo con vídeos observados y cobertura propia
# contrastada con su catálogo; audio-only, desconocidos, parciales y mixtos no
# acreditan equivalencias. No cambia identidad/metadatos descriptivos ni hace red.
# ------------------------------------------------------------
def anchor_video_coverage(row, catalog):
    if catalog is None:
        return False
    try:
        files = files_for(row)
        regular, _, specials, _ = video_evidence(files)
        if not (regular or specials):
            return False
        _, seasons, episodes, aliases, _ = catalog
        resolved = resolve_season(row.original_title or '', row.description_override
            if row.description_override is not None else row.description or '',
            files=files, seasons=seasons, episodes=episodes, aliases=aliases, hint=row.parsed_season)
        return resolved.number == row.parsed_season and not resolved.review
    except (ValueError, TypeError):
        return False


# ------------------------------------------------------------
# Busca anclas locales equivalentes (máximo 100 por hilo), con decisiones válidas,
# sin asumir coincidencia por texto ni extender secuelas como temporadas. Exige
# un solo par(serie,temporada); discrepancias permanecen para revisión. Sin red.
# Además requiere cobertura de vídeo propia en cada ancla, nunca solo audio. Un especial no
# sirve de ancla a otro torrent de su mismo hilo, que suele reunir arcos, películas y OVA.
# ------------------------------------------------------------
def anchors_for(session, row, observed, anchor_guid=None):
    tids = {observed['thread_id']} | {edge.get('thread_id') for edge in observed['relations']
        if isinstance(edge, dict) and edge.get('kind') == 'otros fansubs' and type(edge.get('thread_id')) is int}
    urls = [f'https://foro.unionfansub.com/showthread.php?tid={tid}' for tid in tids]
    choices = []
    from sqlalchemy import or_
    for anchor in session.exec(select(TorrentCache).where(or_(TorrentCache.forum_url.in_(urls),
            TorrentCache.guid == anchor_guid),
            TorrentCache.identification_status == 'ready', TorrentCache.parsed_season >= 0,
            TorrentCache.normalization_status == 'ready').order_by(TorrentCache.guid).limit(101)):
        if anchor.guid == row.guid or not valid_evidence(session, anchor):
            continue
        source = observation(anchor)
        reason = equivalent(source, observed) if source else None
        if reason == 'mismo_hilo' and anchor.parsed_season == 0:
            continue
        if reason and anchor_video_coverage(anchor, catalog_evidence(session, anchor.series_id)):
            choices.append((anchor, reason))
    if len(choices) > 100 or len({(a.series_id, a.parsed_season) for a, _ in choices}) != 1:
        return None
    return choices[0] if choices else None


# ------------------------------------------------------------
# Aplica evidencia de foro en transacción única. Protege manuales/IDs ya listos
# distintos; relaciones solo transfieren identidad acreditada y temporada que
# supere validación propia de archivos/cours. Guarda procedencia separada de
# snapshot, sin copiar codecs/fansub/hash. No red; caller notifica tras commit.
# La comprobación de precuela especial consulta únicamente hilos ya en caché.
# La resolución propia recibe el año de la obra y los nombres de la serie como en
# el worker: un especial heredado conserva su episodio S00 y una temporada lejos
# del año de la obra no se hereda.
# Usa: anchors_for, dated_first_season, sequel_block, season_resolution.resolve_season,
# forum_work_year y forum_single_work. La usan: identity_runner y forum_discovery.
# ------------------------------------------------------------
def apply_forum(engine, guid, *, anchor_guid=None):
    with catalog_session(engine, write=True) as session:
        row = session.get(TorrentCache, guid)
        if row is None:
            return False
        observed = observation(row)
        if not observed:
            return False
        existing = session.get(TorrentForumEvidence, guid)
        if existing and not valid_evidence(session, row):
            session.delete(existing)
            if existing.inferred_identity and row.identity_source != 'manual':
                row.identification_status = 'pending'
            if row.normalization_source != 'manual':
                row.normalization_status = 'pending'
                row.parsed_season = -1
                row.covered_episode_start = row.covered_episode_end = None
            session.add(row)
            session.flush()
        if row.normalization_source == 'manual':
            return False
        choice = anchors_for(session, row, observed, anchor_guid)
        inferred_identity = row.identification_status != 'ready'
        block = None
        if choice:
            anchor, reason = choice
            if row.series_id and row.identification_status == 'ready' and row.series_id != anchor.series_id:
                logger.warning('Foro en conflicto con identidad confirmada | guid=%s | ancla=%s',
                    guid, anchor.guid, extra={'category': 'METADATA'})
                return False
            if row.identity_source == 'manual' and row.series_id != anchor.series_id:
                return False
            catalog = catalog_evidence(session, anchor.series_id)
            hint, source_token = anchor.parsed_season, row_token(anchor, decision=True)
        else:
            if row.identification_status != 'ready' or row.series_id is None:
                return False
            catalog = catalog_evidence(session, row.series_id)
            if not catalog:
                return False
            hint, block = dated_first_season(row, observed, catalog, session), None
            if hint is not None:
                anchor, reason, source_token = row, 'foro_fecha_y_secuela_scoped', row_token(row)
            else:
                sequel = sequel_block(session, row, observed, catalog)
                if sequel is None:
                    return False
                anchor, block = sequel
                hint, reason, source_token = block[0], 'foro_secuela_por_bloques', row_token(anchor, decision=True)
        if not catalog:
            return False
        title = row.original_title or row.tracker_title or ''
        description = row.description_override if row.description_override is not None else row.description or ''
        try:
            own = normalize_release(title, description)
            if own.needs_review:
                return False
            files = files_for(row)
            result = resolve_season(title, description, seasons=catalog[1], episodes=catalog[2],
                aliases=catalog[3], files=files, hint=hint, work_year=forum_work_year(row),
                names=[catalog[0].title, *(catalog[0].aliases or ())],
                single_work=forum_single_work(row.tracker_metadata_json))
            # Sin vídeos propios no publicamos una temporada de vídeo por herencia.
            regular, _, specials, _ = video_evidence(files)
            if not regular and not specials:
                return False
        except (ValueError, TypeError):
            return False
        if result.number < 0:
            return False
        if block is not None and (result.number, result.start, result.end) != block[:3]:
            return False  # los archivos no cubren exactamente el bloque de la secuela
        if row.normalization_status == 'ready' and row.parsed_season >= 0:
            return False  # no sustituir decisiones independientes ni crear ciclos
        if inferred_identity:
            if row.identity_source == 'manual':
                return False
            apply_identity_decision(session, guid, IdentityDecision(series_id=catalog[0].id,
                source='automatic', input_revision=row.identity_input_revision))
        if row.normalization_source == 'manual':
            return False
        apply_normalization_decision(session, guid, NormalizationDecision(
            normalized_title=release_title(title, canonical=catalog[0].title, season=result.number),
            parsed_season=result.number, source='automatic',
            covered_episode_start=result.start, covered_episode_end=result.end))
        session.refresh(row)
        record = session.get(TorrentForumEvidence, guid) or TorrentForumEvidence(torrent_guid=guid,
            anchor_guid=anchor.guid, series_id=catalog[0].id, source_token='', target_token='', catalog_token='', reason=reason)
        record.anchor_guid, record.series_id, record.season_number = anchor.guid, catalog[0].id, result.number
        record.source_token, record.target_token, record.catalog_token = source_token, row_token(row), catalog[-1]
        record.reason, record.inferred_identity = reason, inferred_identity
        session.add(record)
        logger.info('Equivalencia del foro confirmada | guid=%s | ancla=%s | tvdb=%s | temporada=%s | motivo=%s',
            guid, anchor.guid, catalog[0].tvdb_id, result.number, reason, extra={'category': 'METADATA'})
        return True


# ------------------------------------------------------------
# Vecinos cacheados del mismo hilo/grupo y de sus hilos de secuela (para que
# el árbol de relaciones avance un eslabón cada vez que se acredita un ancla);
# máximo 200 GUIDs por señal. Sin HTTP, solo identificadores. El grupo faltante
# lo descubre el job supervisado.
# ------------------------------------------------------------
def related_guids(engine, guid):
    with catalog_session(engine) as session:
        row = session.get(TorrentCache, guid)
        observed = observation(row) if row else None
        if not observed:
            return []
        tids = {observed['thread_id']} | {edge.get('thread_id') for edge in observed['relations']
            if isinstance(edge, dict) and edge.get('kind') in ('otros fansubs', 'secuela')
            and type(edge.get('thread_id')) is int}
        return list(session.exec(select(TorrentCache.guid).where(TorrentCache.forum_url.in_(
            [f'https://foro.unionfansub.com/showthread.php?tid={tid}' for tid in tids])).limit(200)))


# ------------------------------------------------------------
# Revalida decisiones derivadas por páginas 100 tras señales del worker. Cambios
# de ancla/catálogo reabren solo trabajo automático, incrementan revisión y
# retiran procedencia inválida en mismo commit. Manuales quedan independientes;
# no red ni historial global. Devuelve número de revisiones reabiertas.
# ------------------------------------------------------------
def revalidate_derived(engine):
    cursor, changed = '', 0
    while True:
        with catalog_session(engine, write=True) as session:
            records = session.exec(select(TorrentForumEvidence).where(
                TorrentForumEvidence.torrent_guid > cursor).order_by(TorrentForumEvidence.torrent_guid).limit(100)).all()
            if not records:
                return changed
            cursor = records[-1].torrent_guid
            for evidence in records:
                row = session.get(TorrentCache, evidence.torrent_guid)
                if row is None or valid_evidence(session, row):
                    continue
                if evidence.inferred_identity and row.identity_source != 'manual':
                    row.identification_status = 'pending'
                    row.identification_attempt_count = 0
                    row.identification_next_retry_at = None
                if row.normalization_source != 'manual':
                    row.normalization_status = 'pending'
                    row.normalization_next_retry_at = None
                    row.parsed_season = -1
                    row.covered_episode_start = row.covered_episode_end = None
                row.identity_input_revision += 1
                session.add(row)
                session.delete(evidence)
                changed += 1
                logger.info('Evidencia del foro invalidada; revisión automática pendiente | guid=%s',
                    row.guid, extra={'category': 'METADATA'})
