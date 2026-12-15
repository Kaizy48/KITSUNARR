"""Contexto y filtros de búsqueda M6, independientes de scraping e identidad."""

import asyncio
from dataclasses import dataclass, replace, field
from datetime import date
import re
import unicodedata

from sqlmodel import select
from core.app.catalog_io import catalog_session
from core.database.models import Series, Episode
from core.app.indexers.base import SearchResults, IndexerSearchError, IndexerResultError
from core.app.indexers.availability import TrackerUnavailable
from services.metadata.catalog import CatalogError, SonarrCatalog, database_call
from services.arr.sonarr_client import SonarrError
from services.metadata.normalization import normalize_release
from services.metadata.identity import CandidateSet
from core.app.logger import logger

SEARCH_SECONDS = 90.0
CONTEXT_SECONDS = 15.0
INT32 = 2**31 - 1


class SearchError(ValueError):
    # ------------------------------------------------------------
    # Error local cerrado; no incorpora parámetros, respuestas ni credenciales.
    # Recibe código interno y produce ValueError descriptivo, sin I/O.
    # ------------------------------------------------------------
    def __init__(self, code):
        messages = {"invalid": "Parámetros de búsqueda no válidos.",
                    "unsupported": "Tipo de búsqueda no soportado.",
                    "identity": "No se pudo resolver la serie solicitada mediante Sonarr.",
                    "unavailable": "El catálogo Sonarr no está disponible para resolver esta búsqueda."}
        self.code = code if code in messages else "invalid"
        super().__init__(messages[self.code])


@dataclass(frozen=True)
class SearchContext:
    action: str = "search"
    text: str = ""
    tvdb_id: int | None = None
    season: int | None = None
    episode: int | None = None
    absolute_episode: int | None = None
    air_date: date | None = None
    limit: int = 50
    offset: int = 0
    categories: tuple[int, ...] = ()
    tracker_query: str = ""
    source: str = "text"
    episode_targets: tuple[tuple[int, int], ...] = ()
    tracker_aliases: tuple[str, ...] = ()
    query_candidates: CandidateSet | None = field(default=None, repr=False)
    interactive: bool = False
    filter_aliases: tuple[str, ...] = ()


# ------------------------------------------------------------
# Lee aliases de un parámetro y rechaza valores ambiguos/repetidos distintos.
# Acepta QueryParams o mapping de tests, sin SQL/red ni echo del valor inválido.
# ------------------------------------------------------------
def parameter(params, *names):
    values = []
    for name in names:
        values.extend(params.getlist(name) if hasattr(params, "getlist") else
                      [params[name]] if name in params else [])
    values = {str(value).strip() for value in values}
    if len(values) > 1:
        raise SearchError("invalid")
    return next(iter(values), None)


# ------------------------------------------------------------
# Entero decimal ASCII acotado, sin coerción bool/float/signos ni strings enormes.
# None/vacío es ausencia. Error seguro antes de I/O; mínimos varían por campo.
# ------------------------------------------------------------
def number(value, *, minimum=0, maximum=INT32):
    if value is None or value == "":
        return None
    value = str(value)
    if not value.isascii() or not value.isdecimal() or len(value) > 10:
        raise SearchError("invalid")
    result = int(value)
    if not minimum <= result <= maximum:
        raise SearchError("invalid")
    return result


# ------------------------------------------------------------
# Construye consulta inmutable: ID no es texto, q numérico con ID y sin S/E es
# absoluto anime. Texto numérico sin ID permanece nombre literal (ej. 86).
# Admite fecha daily season=YYYY,ep=MM/DD sin tratar año como temporada real.
# Valida tamaño/controles/categorías/paginación antes de consultar servicios.
# ------------------------------------------------------------
def parse_search(params, *, interactive=False):
    action = "search" if interactive else (parameter(params, "t") or "search").lower()
    if action == "tv-search":
        action = "tvsearch"
    if action not in ("search", "tvsearch"):
        raise SearchError("unsupported")
    text = parameter(params, "q") or ""
    if len(text) > 500 or any(unicodedata.category(c) in ("Cc", "Cs") for c in text):
        raise SearchError("invalid")
    external = number(parameter(params, "tvdbid", "tvdbId", "tvdb"), minimum=1)
    season = number(parameter(params, "season"))
    raw_episode = parameter(params, "ep", "episode")
    air_date = None
    if raw_episode and "/" in raw_episode:
        try:
            if season is None or not re.fullmatch(r"[0-9]{2}/[0-9]{2}", raw_episode):
                raise ValueError
            month, day = map(int, raw_episode.split("/"))
            air_date = date(season, month, day)
        except (ValueError, OverflowError):
            raise SearchError("invalid") from None
        season, episode = None, None
    else:
        episode = number(raw_episode)
    absolute = number(text) if external and season is None and episode is None and air_date is None and text.isascii() and text.isdecimal() else None
    raw_categories = parameter(params, "cat") or ""
    if len(raw_categories) > 200 or len(raw_categories.split(",")) > 20:
        raise SearchError("invalid")
    category_values = {number(item, minimum=1) for item in raw_categories.split(",")} if raw_categories else set()
    if None in category_values:
        raise SearchError("invalid")
    categories = tuple(sorted(category_values))
    limit = number(parameter(params, "limit"), minimum=1, maximum=100)
    offset = number(parameter(params, "offset"))
    return SearchContext(action, text, external, season, episode, absolute, air_date,
        limit if limit is not None else 50, offset or 0, categories,
        tracker_query=text, source="rss" if not text and external is None else "text", interactive=interactive)


# ------------------------------------------------------------
# Lee únicamente maestro acreditado y correspondencias absolutas ya disponibles;
# no obtiene episodios por HTTP ni utiliza tablas de proveedores paralelos. Máximo64 alternativas;
# demasiadas equivalencias se consideran ambiguas y no sirven para filtrar.
# Incluye aliases acreditados para búsquedas acotadas, sin aliases de otras autoridades.
# ------------------------------------------------------------
def local_context(engine, external, absolute=None):
    with catalog_session(engine) as session:
        series = session.exec(select(Series).where(Series.tvdb_id == external,
            Series.origin != "imported", Series.identity_verified_at.is_not(None))).first()
        if series is None:
            return None
        targets = []
        if absolute is not None:
            targets = session.exec(select(Episode.season_number, Episode.episode_number).where(
                Episode.series_id == series.id, Episode.absolute_number == absolute).limit(65)).all()
        return series.title, tuple(tuple(row) for row in targets) if len(targets) <= 64 else (), series.aliases


# ------------------------------------------------------------
# Interactiva retorna texto literal sin Sonarr. Torznab usa hipótesis GET-only
# sin materializar maestros; ID resuelve nombres y texto obtiene candidatos.
# Compatibilidad local permite consumidores sin catálogo completo. No IA/proveedores externos,
# altas ni comandos; ID no resuelto nunca se transforma en browse general.
# Evidencia privada se revalida al persistir, sin adjuntarla al payload público.
# Catálogo compartido rechaza busy; cancelación cancela/draina la operación propia.
# Todos los nombres distintos comparten presupuesto operativo M6; el prefiltro
# recibe los mismos nombres de la única serie resuelta. Sin nuevas consultas
# de metadatos ni mezcla de aliases de otras hipótesis del pool.
# ------------------------------------------------------------
async def resolve_search(context, engine, catalog=None):
    # Interactiva es texto literal: sin aliases ni consultas/semillas Sonarr.
    if context.interactive:
        return replace(context, tvdb_id=None, tracker_aliases=(), filter_aliases=(), query_candidates=None)
    if isinstance(catalog, SonarrCatalog):
        try:
            async with asyncio.timeout(CONTEXT_SECONDS):
                found = (await catalog.query_hypothesis(context.tvdb_id) if context.tvdb_id else
                         await catalog.discover_candidates(context.text) if context.text else None)
            if found is None:
                return context
            from services.metadata.identity import rank_candidates, obvious_identity
            chosen_id = context.tvdb_id or obvious_identity(rank_candidates(context.text, found.candidates))
            chosen = next((row for row in found.candidates if row.tvdb_id == chosen_id), None)
            if context.tvdb_id and chosen is None:
                raise SearchError('identity')
            query = context.text if context.text and context.absolute_episode is None else chosen.title if chosen else ''
            names = search_names(query, chosen.title, chosen.aliases) if chosen else (query,)
            return replace(context, tracker_query=query, tracker_aliases=names,
                filter_aliases=names if chosen else (),
                source='sonarr', query_candidates=replace(found, obvious_id=chosen_id))
        except (SonarrError, CatalogError, TimeoutError):
            if context.tvdb_id:
                raise SearchError('unavailable') from None
            return context
    if context.tvdb_id is None:
        if catalog is None or not context.text:
            return context
        try:
            async with asyncio.timeout(CONTEXT_SECONDS):
                found = await catalog.find_candidates(context.text, prefer_exact=True)
            if not isinstance(found, CandidateSet):
                return context
            chosen = next((row for row in found.candidates if row.tvdb_id == found.obvious_id), None)
            names = search_names(context.text, chosen.title, chosen.aliases) if chosen else (context.text,)
            return replace(context, query_candidates=found, tracker_aliases=names,
                filter_aliases=names if chosen else ())
        except (SonarrError, CatalogError, ValueError, TimeoutError):
            logger.info('Consulta textual sin candidatos Sonarr disponibles; se conserva búsqueda tracker.', extra={'category': 'SONARR'})
            return context
    identity_available = True
    if isinstance(catalog, SonarrCatalog):
        try:
            # La biblioteca valida la conexión al arrancar/cambiar destino; TTL
            # reutiliza su copia. No acreditar filas de otra instancia Sonarr.
            async with asyncio.timeout(CONTEXT_SECONDS):
                await catalog.sync_library()
        except (SonarrError, CatalogError, TimeoutError):
            identity_available = False
            logger.info('Búsqueda por ID con copia local, sin identificación directa: Sonarr no se pudo revalidar.', extra={'category': 'SONARR'})
    try:
        local = await database_call(local_context, engine, context.tvdb_id, context.absolute_episode)
    except CatalogError:
        raise SearchError("unavailable") from None
    if local is None:
        if catalog is None:
            raise SearchError("unavailable")
        try:
            async with asyncio.timeout(CONTEXT_SECONDS):
                result = await catalog.resolve(context.tvdb_id)
            if not result.get("success"):
                raise SearchError("identity")
            local = await database_call(local_context, engine, context.tvdb_id, context.absolute_episode)
        except (SonarrError, CatalogError, TimeoutError):
            raise SearchError("unavailable") from None
    if local is None:
        raise SearchError("identity")
    title, targets, aliases = local
    # Texto explícito sigue siendo útil como alias; q absoluto nunca se usa como nombre.
    query = context.text if context.text and context.absolute_episode is None else title
    from services.metadata.query_identity import query_candidate
    found = await database_call(query_candidate, engine, context.tvdb_id) if identity_available else None
    return replace(context, tracker_query=query, source="sonarr", episode_targets=targets,
                   tracker_aliases=search_names(query, title, aliases), query_candidates=found,
                   filter_aliases=search_names(query, title, aliases))


# ------------------------------------------------------------
# Deduplica TODOS los nombres acreditados en orden consulta/canónico/aliases,
# sin truncar su cantidad. Solo pliega caja/Unicode/espacios: mantiene distintas
# variantes con puntuación porque el buscador tracker puede interpretarlas de
# forma diferente. Omite nombres inválidos/vacíos/largos; sin I/O ni identidad.
# ------------------------------------------------------------
def search_names(query, title, aliases):
    names, seen = [], set()
    for name in [query, title, *aliases]:
        if not isinstance(name, str) or len(name) > 500 or any(unicodedata.category(c) == 'Cc' for c in name):
            continue
        key = ' '.join(unicodedata.normalize('NFKC', name).casefold().split())
        if any(c.isalnum() for c in key) and key not in seen:
            names.append(name); seen.add(key)
    return tuple(names)


# Marca de episodio al final de un texto de búsqueda: SxxEyy[-Ezz], «S3 10» o un
# número suelto (absoluto de anime). El texto anterior queda en el grupo base.
_EPISODE_TEXT = re.compile(r'^(?P<base>.*?\S)\s+(?:(?P<marked>S\d{1,2}E\d{1,4}(?:-?E?\d{1,4})?|S\d{1,2}\s+E?\d{1,4})'
                           r'|(?P<number>E?\d{1,4}))$', re.I)


# ------------------------------------------------------------
# Decide si una petición Torznab pide episodios sueltos. El tracker solo publica
# temporadas completas, partes y especiales, así que estas consultas no se envían
# a él. Devuelve (es_episodio, base) donde base es el título sin la marca final
# (o None):
# - parámetros ep, número absoluto o fecha daily → episodio sin base;
# - texto con SxxEyy o «Sx N» al final → episodio con base;
# - texto con un número suelto al final → solo candidato (False, base): el caller
#   lo confirma si la base es una serie de la biblioteca y el texto completo no.
# La búsqueda literal de la WebUI nunca es episodio. Pura. La usa torznab_endpoint.
# ------------------------------------------------------------
def episode_request(context):
    if context.interactive:
        return False, None
    if context.episode is not None or context.absolute_episode is not None or context.air_date is not None:
        return True, None
    match = _EPISODE_TEXT.match(' '.join((context.text or '').split()))
    if not match:
        return False, None
    return bool(match['marked']), match['base']


# ------------------------------------------------------------
# True si el nombre contiene alguna letra latina. Un nombre solo en japonés,
# chino o cirílico no coincide con las fichas como frase y, como consulta
# amplia, devuelve el catálogo entero. Puro. La usa search_plan.
# ------------------------------------------------------------
def has_latin(name):
    return any(c.isalpha() and 'LATIN' in unicodedata.name(c, '') for c in name)


# ------------------------------------------------------------
# Signos tipográficos que el buscador del tracker trata como separador de palabra:
# una frase con «A×B» se parte en palabras de una letra (demasiado cortas, se ignoran)
# y además deja de aplicar el filtro de categorías. Se sustituyen por su equivalente ASCII.
# ------------------------------------------------------------
_TRACKER_FOLD = str.maketrans({'×': 'x', '’': "'", '‘': "'", '–': '-', '—': '-', '“': '"', '”': '"'})


# ------------------------------------------------------------
# Nombre listo para el buscador del tracker: signos tipográficos a ASCII
# (_TRACKER_FOLD) y espacios colapsados. Pura. La usan search_plan y phrase_variants.
# ------------------------------------------------------------
def tracker_name(name):
    return ' '.join(name.translate(_TRACKER_FOLD).split())


# ------------------------------------------------------------
# Variantes de reserva para la búsqueda por frase:
# - la parte anterior a «:», « - », «!» o «?» (mín. 4 caracteres);
# - el nombre sin año final entre paréntesis;
# - el prefijo común (mín. 2 palabras y 8 caracteres) de cada par de nombres
#   que empiezan igual.
# Recuperan fichas tituladas con un nombre más corto que el de Sonarr. Excluye
# las que ya son un nombre (sin distinguir caja); máximo 4. Compara los nombres ya
# pasados por tracker_name: «A×B» y «AxB» no generan un prefijo común sin la palabra
# distintiva. Pura. Usa tracker_name. La usa search_plan.
# ------------------------------------------------------------
def phrase_variants(names):
    names = [tracker_name(name) for name in names]
    known = {' '.join(name.casefold().split()) for name in names}
    found = []
    for name in names:
        bare = re.sub(r'\s*\(\d{4}\)\s*$', '', name)
        if bare != name:
            found.append(bare)
        for separator in (':', ' - ', '!', '?'):
            head = name.split(separator)[0].strip()
            if separator in name and len(head) >= 4:
                found.append(head)
    for index, left in enumerate(names):
        for right in names[index + 1:]:
            common = []
            for a, b in zip(left.split(), right.split()):
                if a.casefold() != b.casefold():
                    break
                common.append(a)
            prefix = ' '.join(common).rstrip(' :-!?,;')
            if len(common) >= 2 and len(prefix) >= 8:
                found.append(prefix)
    result = []
    for variant in found:
        variant = variant.rstrip(' :-!?,;')
        key = ' '.join(variant.casefold().split())
        if key not in known and has_latin(variant):
            known.add(key)
            result.append(variant)
    return result[:4]


# ------------------------------------------------------------
# Orden de consultas al tracker como pares (nombre, frase):
# 1. cada nombre con letras latinas como frase exacta;
# 2. después sus variantes de reserva, también como frase.
# La consulta amplia (modo anterior, palabras sueltas) queda como reserva, que
# search_context_indexer solo usa si la frase no devuelve ninguna ficha. La
# búsqueda literal de la WebUI y los indexadores sin frase conservan el modo
# amplio. Los nombres pasan por tracker_name y se deduplican sin distinguir caja
# («Nombre A×B» y «Nombre AxB» son una sola consulta).
# Pura. Usa has_latin, tracker_name y phrase_variants. La usa search_context_indexer.
# ------------------------------------------------------------
def search_plan(names, *, phrase):
    if not phrase:
        return [(name, False) for name in names], []
    latin, seen = [], set()
    for name in (tracker_name(name) for name in names if has_latin(name)):
        if name.casefold() not in seen:
            seen.add(name.casefold())
            latin.append(name)
    if not latin:
        return [(name, False) for name in names], []
    plan = [(name, True) for name in latin] + [(name, True) for name in phrase_variants(latin)]
    return plan, [(name, False) for name in latin]


# ------------------------------------------------------------
# Consulta principal y TODOS los aliases Sonarr bajo el deadline operativo de
# SearchJobs; sin corte numérico por fichas. Con callback guarda solo referencias
# GUID ya confirmadas, sin retener descripciones/archivos entre páginas/aliases.
# Deduplica por GUID y no atribuye identidad por nombre.
# Cortes posteriores conservan resultados previos como parciales, no vacío falso.
# Un alias fallido no impide probar los siguientes. Si todos fallan sin fichas,
# propaga error; storage fallido/deadline detienen, no generan más solicitudes.
# Aliases de filtrado son datos locales, no peticiones extra; interactiva fuerza
# una consulta literal sin alternativas aunque reciba un contexto mal construido.
# on_result async confirma cada ficha durante el raspado; solo entonces se añade
# a resultados/seen. La misma ficha no se entrega dos veces por alias. Adapters
# sin capacidad progresiva se adaptan al terminar. Cortes preservan lo confirmado.
# TrackerUnavailable detiene los aliases restantes (no se insiste contra un
# tracker caído): con fichas ya confirmadas devuelve parcial, sin ellas propaga.
# TrackerQueryRejected (consulta concreta) solo salta al siguiente alias.
# Con indexadores que admiten frase (supports_phrase_search) sigue search_plan:
# frases y variantes primero, modo amplio solo si todas terminaron sin fichas
# y sin errores.
# ------------------------------------------------------------
async def search_context_indexer(indexer, context, cookie, deadline, *, on_result=None):
    names = ((context.tracker_query,) if context.interactive else
        search_names(context.tracker_query, '', context.tracker_aliases) or ('',))
    filter_options = {'filter_aliases': context.filter_aliases} if context.filter_aliases and not context.interactive else {}
    phrase = (not context.interactive and getattr(indexer, 'supports_phrase_search', False) is True
              and any(name.strip() for name in names))
    plan, broad = search_plan(names, phrase=phrase)
    results, seen = SearchResults(), set()
    completed, last_error = 0, None

    # --------------------------------------------------------
    # Entrega una ficha válida una vez al consumidor async antes de marcarla
    # como recibida. Callback fallido no cuenta como guardado; error cerrado
    # permite al contexto conservar lo anterior. Sin HTTP/SQL propios.
    # --------------------------------------------------------
    async def deliver(row):
        guid = row.get('guid')
        if not guid or guid in seen:
            return
        if on_result is not None:
            try:
                await on_result(row)
            except Exception as error:
                logger.error('Guardado progresivo fallido | guid=%s | motivo=%s',
                    guid, type(error).__name__, extra={'category': 'CACHE'})
                raise IndexerResultError('No se pudo confirmar la ficha obtenida.') from None
        seen.add(guid)
        results.append({'guid': guid} if on_result is not None else row)

    number = 0
    while True:
        if number >= len(plan):
            # Solo si las frases terminaron sin error y sin fichas: un fallo no es «no existe».
            if not broad or results or last_error is not None or asyncio.get_running_loop().time() >= deadline:
                break
            logger.info('Ninguna frase trajo fichas; se repite en modo amplio | nombres=%s',
                        len(broad), extra={'category': 'INDEXER'})
            plan, broad = plan + broad, []
        name, as_phrase = plan[number]
        number += 1
        logger.info('Consulta tracker | nombre=%s | modo=%s | alternativa=%s/%s | contexto=%s',
                    name, 'frase' if as_phrase else 'amplia', number, len(plan),
                    'sonarr' if context.query_candidates else context.source, extra={'category': 'INDEXER'})
        options = dict(filter_options, phrase=True) if as_phrase else filter_options
        try:
            rows = await search_indexer(indexer, name, cookie, deadline,
                on_result=deliver, skip_guids=seen, **options)
        except (TimeoutError, IndexerResultError, TrackerUnavailable):
            if not results:
                raise
            results.partial = True
            break
        except (SearchError, IndexerSearchError) as error:
            results.partial = True
            last_error = error
            logger.warning('Consulta tracker no completada | alternativa=%s/%s | motivo=%s',
                number, len(plan), type(error).__name__, extra={'category': 'INDEXER'})
            if asyncio.get_running_loop().time() >= deadline:
                break
            continue
        completed += 1
        results.partial = results.partial or rows.partial
        for row in rows:
            await deliver(row)
    if not completed and not results and last_error is not None:
        raise last_error
    return results


# ------------------------------------------------------------
# Extrae evidencia inequívoca SxxExx[-Eyy] o E/EP explícito en título; conserva
# rangos sin expandir y no confunde HEVC, EAC3, resoluciones ni partes de palabras.
# Entradas largas/conflictivas quedan desconocidas, no provocan exclusión. Un
# pack multitemporada conserva rango de temporadas, pero no atribuye la lista
# global de episodios a cada temporada: esa relación no queda acreditada.
# ------------------------------------------------------------
def release_numbers(title):
    if not isinstance(title, str) or len(title) > 2000:
        return None, ()
    try:
        season = normalize_release(title).season
        season_range = None if season.conflict or season.start < 0 else (season.start, season.end)
        if season.conflict:
            return None, ()
        if season_range and season_range[0] != season_range[1]:
            return season_range, ()
    except ValueError:
        season_range = None
    ranges = []
    pattern = r"(?i)(?<!\w)(?:S[0-9]+)?(?:E|EP)([0-9]+)(?:\s*[-–]\s*E?([0-9]+))?(?!\w)"
    for match in re.finditer(pattern, title):
        try:
            start = number(match[1]); end = number(match[2]) if match[2] else start
        except SearchError:
            return season_range, ()
        if start > end or len(ranges) >= 64:
            return season_range, ()
        ranges.append((start, end))
    return season_range, tuple(ranges)


# ------------------------------------------------------------
# Solo excluye contradicciones: identidad acreditada diferente y numeración
# explícita disjunta. Desconocidos permanecen provisionales; petición no asigna
# identidad ni temporada a la ficha. Absoluto no se compara con episodio normal
# salvo correspondencia local Sonarr de la MISMA serie. Sin SQL/red/mutaciones.
# Usa la misma temporada efectiva que XML, sin resucitar evidencia rechazada.
# Una parte de temporada compara el episodio pedido con su rango acreditado.
# Usa: release_numbers, effective_season_range, covered_episode_range. La usa: torznab.
# ------------------------------------------------------------
def matches_search(item, context):
    known_id = item.get("confirmed_tvdb_id")
    if context.tvdb_id and known_id and known_id != context.tvdb_id:
        return False
    _, episodes = release_numbers(item.get("original_title") or item.get("title") or "")
    seasons = effective_season_range(item)
    covered = covered_episode_range(item)
    if covered is not None and seasons and seasons[0] == seasons[1]:
        episodes = (covered,)
    if context.season is not None and seasons and not seasons[0] <= context.season <= seasons[1]:
        return False
    if context.episode is not None and episodes and not any(a <= context.episode <= b for a, b in episodes):
        return False
    if context.absolute_episode is not None and known_id == context.tvdb_id and context.episode_targets and seasons and episodes:
        return any(seasons[0] <= season <= seasons[1] and any(a <= episode <= b for a, b in episodes)
                   for season, episode in context.episode_targets)
    # Fecha daily desconocida: no comparar con fecha de publicación del torrent.
    return True


# ------------------------------------------------------------
# Rango de episodios acreditado de una parte de temporada (covered_episodes del
# resultado proyectado) como (inicio, fin), solo si acompaña a una temporada vigente
# positiva y es coherente; None en cualquier otro caso. Puro.
# Usa: effective_season_range. La usan: matches_search y torznab._published_episodes.
# ------------------------------------------------------------
def covered_episode_range(item):
    covered = item.get('covered_episodes')
    parsed = item.get('parsed_season')
    if (not isinstance(covered, (list, tuple)) or len(covered) != 2 or type(parsed) is not int or parsed < 0
            or item.get('normalization_status') == 'blocked'):
        return None
    start, end = covered
    return (start, end) if type(start) is int and type(end) is int and 0 <= start <= end else None


# ------------------------------------------------------------
# Contrato único para filtro/XML: una decisión vigente positiva prevalece; una
# revisión negativa no revive temporadas del texto. Solo snapshots todavía no
# evaluados/legacy permiten rangos explícitos. Puro, sin mutación ni I/O.
# ------------------------------------------------------------
def effective_season_range(item):
    parsed = item.get('parsed_season')
    if type(parsed) is int and parsed >= 0 and item.get('normalization_status') != 'blocked':
        return parsed, parsed
    if item.get('season_evaluated') or item.get('normalization_status') == 'blocked':
        return None
    return release_numbers(item.get('original_title') or item.get('title') or '')[0]


# ------------------------------------------------------------
# Consume deadline operativo recibido, sin crear tasks propias. El supervisor
# lo separa del plazo de respuesta HTTP. Adaptador M6 recibe presupuesto restante;
# fallback legacy conserva firma
# pero no puede distinguir [] por error. Timeout externo cancela I/O, no traga
# CancelledError. Sin truncar resultados; conserva partial. Adaptador progresivo
# entrega snapshots al callback y devuelve solo GUIDs, sin retener cuerpos HTTP.
# Solo adapters con supports_filter_aliases=True reciben alternativas para
# descartar ANTES del raspado; conserva firmas de indexadores legacy/simulados.
# supports_progressive_results=True recibe callback y GUIDs entregados; los
# demás conservan firma. El callback legacy se ejecuta al volver al contexto.
# phrase solo llega a adapters con supports_phrase_search=True.
# ------------------------------------------------------------
async def search_indexer(indexer, query, cookie, deadline, *, filter_aliases=(), on_result=None, skip_guids=(), phrase=False):
    async with asyncio.timeout_at(deadline):
        contextual = getattr(indexer, "search_for_context", None)
        if contextual:
            options = {'filter_aliases': filter_aliases} if getattr(indexer, 'supports_filter_aliases', False) is True else {}
            if phrase and getattr(indexer, 'supports_phrase_search', False) is True:
                options['phrase'] = True
            if getattr(indexer, 'supports_progressive_results', False) is True:
                options.update(on_result=on_result, skip_guids=skip_guids)
            results = await contextual(query, cookie,
                budget_seconds=max(.01, deadline - asyncio.get_running_loop().time()),
                max_results=None, **options)
        else:
            method = getattr(indexer, "search_with_deadline", None) or indexer.search
            results = await method(query, cookie)
        if not isinstance(results, list):
            raise SearchError("invalid")
        return SearchResults(results, partial=getattr(results, "partial", False))
