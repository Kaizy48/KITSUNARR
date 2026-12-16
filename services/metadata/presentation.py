"""Compatibilidad temporal de lectura: DTO neutral → vistas/publicador anteriores."""

import json
from sqlmodel import select
from core.database.models import Episode, Series, Season, TorrentCache
from services.metadata.publication import compose_publication_title, canonical_display_title
from services.metadata.season_resolution import audio_only_snapshot, season_spans


# ------------------------------------------------------------
# Proyecta nombres de campos legacy sin escribir sus tablas. Solo identidad
# ready/manual y maestro acreditado/publicable exponen TVDB ID externo; un
# desvínculo explícito no revive valores antiguos. La temporada normalizada es
# independiente del vínculo TVDB. Session opcional ya abierta
# por caller, sin red. Campos compatibles del DTO nunca reviven identidad vieja.
# Canonical/display/publication se calculan desde el maestro vigente, no IA ni
# hipótesis; conserva snapshot/manuales persistidos. No cachea textos entre lecturas.
# covered_episodes expone el rango de una parte de temporada (o None si es completa).
# audio_only marca el audio externo (solo pistas de audio): se muestra, nunca se publica.
# Usa: compose_publication_title, canonical_display_title, forum_resolution.valid_evidence,
# season_resolution.audio_only_snapshot.
# La usan: torznab (resultados y refresco), ui/torrents y la vista de catálogo.
# ------------------------------------------------------------
def torrent_projection(row, session=None):
    series = session.get(Series, row.series_id) if session is not None and row.series_id else None
    linked = bool(series and series.origin != "imported" and series.identity_verified_at
                  and row.identification_status == "ready")
    title_ready = row.normalization_status == "ready" or row.normalization_source == "manual"
    season_source = row.normalization_source
    if session is not None:
        from services.metadata.forum_resolution import valid_evidence
        from core.database.models import TorrentForumEvidence
        evidence = session.get(TorrentForumEvidence, row.guid)
        if evidence:
            if valid_evidence(session, row):
                season_source = evidence.reason
            else:
                linked = linked and (not evidence.inferred_identity or row.identity_source == 'manual')
                title_ready = row.normalization_source == 'manual'
                season_source = 'evidencia_invalidada'
    season = row.parsed_season if title_ready else -1
    # Rango de una parte de temporada; solo acompaña a una temporada vigente.
    covered = ((row.covered_episode_start, row.covered_episode_end)
               if season >= 0 and row.covered_episode_start is not None and row.covered_episode_end is not None else None)
    canonical = series.title if linked else None
    identifier = str(series.tvdb_id) if linked else None
    return {"metadata_source": "sonarr", "tvdb_id": str(series.tvdb_id) if linked else None,
            "tvdb_status": "Listo" if linked else "Error" if row.identification_status == "blocked" else "No Encontrado" if row.identification_status == "not_found" else "Pendiente",
            "ai_translated_title": row.normalized_title if title_ready else None,
            "ai_status": "Manual" if row.normalization_source == "manual" else "Listo" if title_ready else "Pendiente",
            "parsed_season": season,
            "covered_episodes": list(covered) if covered else None,
            "audio_only": audio_only_snapshot(row.file_entries_json),
            "season_source": season_source,
            "canonical_title": canonical,
            "display_title": canonical_display_title(canonical, season, covered),
            "publication_title": compose_publication_title(row.original_title, row.enriched_title,
                identifier, season, canonical=canonical, episodes=covered),
            "tvdb_series_name_es": None,
            "tvdb_series_name_original": series.title if linked else None,
            "tvdb_first_aired": series.first_aired if linked else None,
            "tvdb_series_status": series.status if linked else None}


# ------------------------------------------------------------
# Añade `season_spans` a fichas ya proyectadas de la WebUI: la lista de {season, start, end,
# full} que cubre un torrent de varias temporadas, o None. Solo mira fichas vinculadas, sin
# temporada y no fijadas a mano; lee los episodios de cada serie una vez. Se calcula al leer:
# no se guarda ni llega a Torznab. Archivos ilegibles dejan None.
# Recibe la sesión y pares (fila, dto), que modifica. Usa: season_resolution.season_spans.
# La usan: las rutas /cache/series/{tvdb_id} y /cache/torrent/{guid} de ui/torrents.
# ------------------------------------------------------------
def attach_season_spans(session, pairs):
    from core.app.catalog_format import strict_loads, CatalogFormatError
    catalogs = {}
    for row, item in pairs:
        item['season_spans'] = None
        if (item.get('tvdb_id') is None or item.get('parsed_season') != -1 or not row.file_entries_json
                or row.normalization_source == 'manual' or len(row.file_entries_json) > 2 * 1024 * 1024):
            continue
        if row.series_id not in catalogs:
            series = session.get(Series, row.series_id)
            catalogs[row.series_id] = ([series.title, *(series.aliases or ())], [
                dict(zip(('season_number', 'episode_number', 'absolute_number'), found)) for found in session.exec(
                    select(Episode.season_number, Episode.episode_number, Episode.absolute_number)
                    .where(Episode.series_id == row.series_id, Episode.season_number > 0).limit(20000))])
        names, episodes = catalogs[row.series_id]
        try:
            spans = season_spans(row.original_title or '', strict_loads(row.file_entries_json.encode('utf-8')),
                                 episodes, names)
        except (CatalogFormatError, ValueError, TypeError):
            continue
        if spans:
            last = {}
            for entry in episodes:
                last[entry['season_number']] = max(entry['episode_number'], last.get(entry['season_number'], 0))
            item['season_spans'] = [dict(season=season, start=start, end=end, full=start == 1 and end == last[season])
                                    for season, start, end in spans]


# ------------------------------------------------------------
# DTO de catálogo para componentes existentes; nombres originales no se marcan
# como traducción española. No habilita descarga directa TVDB; artwork neutral
# lo resuelven los helpers/rutas; poster_path conserva fallback compatible
# tracker/logo para consumidores antiguos. Temporadas conservan
# S00/años como claves, no posiciones de array. Expone procedencia, pertenencia
# y fechas sin convertir copia importada en autoridad. Solo consultas SQLite.
# ------------------------------------------------------------
def series_projection(session, series):
    seasons = session.exec(select(Season).where(Season.series_id == series.id).order_by(Season.season_number)).all()
    poster = session.exec(select(TorrentCache.poster_url).where(
        TorrentCache.series_id == series.id, TorrentCache.poster_url.is_not(None),
        TorrentCache.poster_url != "").order_by(TorrentCache.guid).limit(1)).first()
    return {"tvdb_id": str(series.tvdb_id), "series_id": series.id, "metadata_source": "sonarr",
            "origin": series.origin, "in_sonarr_library": series.in_sonarr_library,
            "identity_verified_at": series.identity_verified_at, "metadata_synced_at": series.metadata_synced_at,
            "series_name_es": None, "series_name_original": series.title, "series_name_jp": None,
            "overview_es": series.overview if series.overview_language == "es" else None,
            "overview_original": series.overview, "aliases": json.dumps(series.aliases, ensure_ascii=False),
            "poster_path": poster, "banner_path": None, "first_aired": series.first_aired,
            "status": series.status, "is_full_record": True,
            "seasons_data": json.dumps({str(row.season_number): {"season_number": row.season_number,
                "name": row.title, "image_url": None} for row in seasons})}
