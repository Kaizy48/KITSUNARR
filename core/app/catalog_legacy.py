"""Adaptación acotada del formato de intercambio 0.6.0 a torrent_catalog."""

from core.app.catalog_format import (
    CatalogFormatError, COLLECTIONS, PortableTorrent, check_content, strict_loads,
)


# ------------------------------------------------------------
# Convierte únicamente IDs externos legacy numéricos positivos; None sigue
# ausente. Sin I/O; ValueError seguro ante entrada inválida, sin coerción booleana.
# ------------------------------------------------------------
def external_id(value):
    if value is None:
        return None
    if isinstance(value, str) and value.isascii() and value.isdigit():
        value = int(value)
    if type(value) is not int or not 0 < value <= 2**63 - 1:
        raise CatalogFormatError("El formato origen contiene un ID externo inválido.")
    return value


# ------------------------------------------------------------
# Lee JSON opcional de una columna legacy y exige el tipo declarado. Devuelve
# colección o vacío; no hace I/O y rechaza datos corruptos en lugar de perderlos.
# ------------------------------------------------------------
def legacy_json(value, expected):
    if value is None:
        return expected()
    parsed = strict_loads(value.encode("utf-8")) if isinstance(value, str) else value
    if not isinstance(parsed, expected):
        raise CatalogFormatError("Una colección legacy tiene formato incorrecto.")
    return parsed


# ------------------------------------------------------------
# Valida sobre 0.6.0 conocido y proyecta campos hacia el contrato neutral.
# No escribe DB ni consulta TVDB. Crea maestros mínimos para IDs referenciados
# sin ficha; no inventa autoridad ni títulos nuevos para releases. Omisiones del
# export origen no son recuperables. Solo temporada ausente/NULL legacy pasa a
# -1; conserva S00 y deja otros tipos a la validación estricta de PortableTorrent.
# Errores son fijos sin reflejar contenido; no modifica el payload recibido.
# ------------------------------------------------------------
def adapt_legacy(payload: dict) -> dict:
    allowed = {"type", "version", "exported_at", "generator", "counts", "sensitive_data", "rehydrated_on_import", "torrents", "shows", "episodes", "candidates"}
    if not isinstance(payload, dict) or set(payload) - allowed:
        raise CatalogFormatError("Sobre legacy desconocido.")
    if payload.get("version") != "0.6.0" or payload.get("generator") != "kitsunarr" or payload.get("type") not in ("torrents_only", "tvdb_only", "full_bundle"):
        raise CatalogFormatError("Solo se admite el formato legacy 0.6.0 de Kitsunarr.")
    check_content(payload)
    counts = {key: len(payload.get(key, [])) for key in ("torrents", "shows", "episodes", "candidates") if isinstance(payload.get(key, []), list)}
    if len(counts) != 4 or payload.get("counts") != counts or any(type(number) is not int for number in payload.get("counts", {}).values()):
        raise CatalogFormatError("Conteos o colecciones legacy inválidos.")
    if sum(counts.values()) > 20000:
        raise CatalogFormatError("El catálogo contiene demasiados registros.")
    result = {key: [] for key in COLLECTIONS}
    series_ids, season_keys = set(), set()
    for show in payload.get("shows", []):
        identifier = external_id(show.get("tvdb_id"))
        if identifier is None or identifier in series_ids:
            raise CatalogFormatError("ID de serie ausente o duplicado.")
        series_ids.add(identifier)
        aliases = legacy_json(show.get("aliases"), list)
        title = show.get("series_name_es") or show.get("series_name_original") or show.get("series_name_jp") or f"TVDB {identifier}"
        for name in (show.get("series_name_original"), show.get("series_name_jp")):
            if name and name != title and name not in aliases:
                aliases.append(name)
        result["series"].append({
            "tvdb_id": identifier, "title": title, "aliases": aliases,
            "overview": show.get("overview_es") or show.get("overview_original") or show.get("overview_basic"),
            "overview_language": "es" if show.get("overview_es") else None,
            "poster_url": show.get("poster_path"), "banner_url": show.get("banner_path"),
            "first_aired": show.get("first_aired"), "status": show.get("status"),
        })
        for number, season in legacy_json(show.get("seasons_data"), dict).items():
            if not str(number).isascii() or not str(number).isdigit() or not isinstance(season, dict):
                raise CatalogFormatError("Temporada legacy inválida.")
            season_number = int(number)
            key = (identifier, season_number)
            if key in season_keys:
                raise CatalogFormatError("Temporada legacy duplicada.")
            season_keys.add(key)
            result["seasons"].append({"tvdb_id": identifier, "season_number": season_number, "poster_url": season.get("image_url")})
    for torrent in payload.get("torrents", []):
        data = {field: torrent[field] for field in PortableTorrent.model_fields if field in torrent}
        if data.get("parsed_season") is None:
            data["parsed_season"] = -1
        data["tvdb_id"] = external_id(torrent.get("tvdb_id"))
        data["identity_source"] = "manual" if torrent.get("tvdb_status") == "Manual" else "imported"
        data["normalization_source"] = "manual" if torrent.get("ai_status") == "Manual" else "imported"
        data["normalized_title"] = torrent.get("ai_translated_title")
        if type(data.get("size_bytes")) is int and data["size_bytes"] in (0, 1):
            data["size_bytes"] = None
        result["torrents"].append(data)
    for candidate in payload.get("candidates", []):
        result["candidates"].append({"torrent_guid": candidate.get("torrent_guid"), "tvdb_id": external_id(candidate.get("tvdb_id"))})
    for episode in payload.get("episodes", []):
        identifier = external_id(episode.get("tvdb_id"))
        season = episode.get("season_number")
        key = (identifier, season)
        if key not in season_keys:
            season_keys.add(key)
            result["seasons"].append({"tvdb_id": identifier, "season_number": season})
        result["episodes"].append({
            "tvdb_id": identifier, "season_number": season, "episode_number": episode.get("episode_number"),
            "tvdb_episode_id": external_id(episode.get("episode_id")),
            "title": episode.get("name_es") or episode.get("name_original"),
            "overview": episode.get("overview_es"), "overview_language": "es" if episode.get("overview_es") else None,
            "air_date": episode.get("air_date"),
        })
    for collection in ("torrents", "candidates", "episodes"):
        for row in result[collection]:
            identifier = row["tvdb_id"]
            if identifier is not None and identifier not in series_ids:
                series_ids.add(identifier)
                result["series"].append({"tvdb_id": identifier, "title": f"TVDB {identifier}"})
    return result
