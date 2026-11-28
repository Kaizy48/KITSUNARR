"""Resolución local de temporada: evidencia del release contrastada con Sonarr."""

from dataclasses import dataclass
from pathlib import PurePosixPath
import re

from services.metadata.identity import title_key, identity_title, release_coverage_root
from services.metadata.normalization import normalize_release

_VIDEO = re.compile(r'\.(?:mkv|mp4|avi|webm|m4v|ts|m2ts|ogm|mov|mpg|mpeg|wmv|flv|3gp)$', re.I)
_AUDIO = re.compile(r'\.(?:mka|m4a|aac|ac3|eac3|dts|dtshd|flac|wav|mp3|ogg|opus|wma|aiff)$', re.I)
_AUXILIARY = re.compile(r'\.(?:srt|ass|ssa|sub|idx|txt|nfo|sfv|md5|sha256|cue|log|jpg|jpeg|png|webp|gif)$', re.I)
_EXTRA = re.compile(r'(?<![a-z0-9])(?:ncop\d{0,2}|nced\d{0,2}|op\d{0,2}|ed\d{0,2}|opening|ending|menu|trailer|preview)(?![a-z0-9])', re.I)
_CHECKSUM = re.compile(r'\[[a-f0-9]{7,8}\]|\([a-f0-9]{7,8}\)', re.I)
_SPECIAL = re.compile(r'(?<!\w)(?:ova|oad|specials?|especial(?:es)?|movie|pelicula)(?!\w)|β', re.I)
_EPISODE = re.compile(r'(?<!\w)S([0-9]{1,4})E([0-9]{1,4})(?![0-9])', re.I)
_TAIL_EPISODE = re.compile(r'(?:\s|_)([0-9]{1,4})(?:v[0-9]+)?$', re.I)
_FILE_DECORATION = re.compile(r'\[[^\]]*\]|\([^()]*\)')


@dataclass(frozen=True)
class SeasonResolution:
    number: int = -1
    reason: str = 'sin_evidencia'
    review: bool = False
    videos: int = 0
    extras: int = 0


# ------------------------------------------------------------
# Reconoce SOLO listas observadas no vacías de audio y auxiliares conocidos.
# Ausencia, lista corrupta, archivos comprimidos/desconocidos o cualquier vídeo
# conservan elegibilidad: no prueban audio-only. Puro, máximo5000rutas; no abre
# archivos ni elimina identidad/temporada descriptiva de la biblioteca.
# ------------------------------------------------------------
def audio_only(files):
    if not isinstance(files, (list, tuple)) or not 0 < len(files) <= 5000:
        return False
    audio = False
    for entry in files:
        path = entry.get('path') if isinstance(entry, dict) else None
        if not isinstance(path, str) or not 0 < len(path) <= 4096:
            return False
        if _AUDIO.search(path):
            audio = True
        elif not _AUXILIARY.search(path):
            return False
    return audio


# ------------------------------------------------------------
# Wrapper para snapshot SQL/scraper: JSON ausente/corrupto queda desconocido,
# nunca audio-only. Sin I/O; strict_loads aplica límites de tamaño/profundidad.
# Se comparte al publicar y al validar cobertura de anclas del foro.
# ------------------------------------------------------------
def audio_only_snapshot(raw):
    if isinstance(raw, (list, tuple)):
        return audio_only(raw)
    if not isinstance(raw, str):
        return False
    from core.app.catalog_format import strict_loads, CatalogFormatError
    try:
        return audio_only(strict_loads(raw.encode('utf-8')))
    except (CatalogFormatError, UnicodeError):
        return False


# ------------------------------------------------------------
# Analiza hasta5000rutas observadas (None significa no observado). Separa vídeos,
# extras reconocibles y contenido especial, conservando marcadores de episodio.
# No abre archivos ni deduce duración; devuelve listas acotadas, nunca ignora
# vídeos sobrantes como si fueran automáticamente OP/ED. Excluye checksums del
# análisis semántico; un episodio SxxExx positivo prevalece ante su título Ending.
# Entrada inválida falla; nombres devueltos permanecen intactos.
# ------------------------------------------------------------
def video_evidence(files):
    if files is None:
        return [], [], [], set()
    if not isinstance(files, (list, tuple)) or len(files) > 5000:
        raise ValueError('Lista de archivos inválida.')
    regular, extras, specials, seasons = [], [], [], set()
    for entry in files:
        path = entry.get('path') if isinstance(entry, dict) else None
        if not isinstance(path, str) or not 1 <= len(path) <= 4096:
            raise ValueError('Archivo fuera de contrato.')
        if not _VIDEO.search(path):
            continue
        name = PurePosixPath(path.replace('\\', '/')).name
        semantic = _CHECKSUM.sub('', name)
        numbered_episode = any(int(m.group(2)) > 0 for m in _EPISODE.finditer(semantic))
        extra = _EXTRA.search(semantic)
        if extra and extra.group().casefold() in ('opening', 'ending', 'menu', 'trailer', 'preview'):
            numbered_episode = numbered_episode or bool(re.search(r'\s[-_]\s*[0-9]{1,3}(?:v[0-9]+)?\s*[-_]',
                semantic[:extra.start()], re.I))
        if extra and not numbered_episode:
            extras.append(name)
        elif _SPECIAL.search(semantic):
            specials.append(name)
        else:
            regular.append(name)
            seasons.update(int(m.group(1)) for m in _EPISODE.finditer(path))
            seasons.update(int(m.group(1)) for m in re.finditer(r'(?<!\w)T([0-9]{1,4})(?!\w)', path, re.I))
    return regular, extras, specials, seasons


# ------------------------------------------------------------
# Traduce ámbito scene únicamente si episodios confirman un único destino;
# si no existe mapping admite el número oficial existente. Sin I/O ni heurística
# de sumar/restar temporadas. None significa que Sonarr no respalda la equivalencia.
# ------------------------------------------------------------
def official_season(number, known, episodes):
    mapped = {row['season_number'] for row in episodes if row.get('scene_season_number') == number}
    if len(mapped) == 1:
        return next(iter(mapped))
    return number if not mapped and number in known else None


# ------------------------------------------------------------
# Compara alias completo con título sin prefijo generado; preserva símbolos de
# secuela∬/∽ que title_key elimina. No recorta palabras ni acepta un alias base
# como prueba de S02. Devuelve ámbitos oficiales acreditables, sin red/estado.
# Variantes Season2/2ndSeason coinciden solo con marcador explícito equivalente
# y raíz exacta; nunca se usa el alias base para inferir número.
# ------------------------------------------------------------
def alias_seasons(title, aliases, known, episodes):
    source = re.sub(r'^\s*\[Union Fansub[^\]]*\]\s*', '', title, flags=re.I)
    source = re.sub(r'\[(?:Serie|Audio[^\]]*)\]', '', source, flags=re.I).strip()
    key, symbols = title_key(source), set(source) & set('∬∽∫')
    selected = set()
    explicit = normalize_release(source, '').season
    source_number = official_season(explicit.start, known, episodes) if explicit.start >= 0 and explicit.start == explicit.end and not explicit.conflict else None
    for alias in aliases:
        name = alias['title']
        direct, scene = alias.get('season_number'), alias.get('scene_season_number')
        mapped_scope = direct if direct is not None and direct in known else official_season(scene, known, episodes) if scene is not None else None
        equivalent_marker = (source_number is not None and mapped_scope == source_number
            and title_key(identity_title(source)).replace(' ', '') == title_key(identity_title(name)).replace(' ', ''))
        if (title_key(name) != key and not equivalent_marker) or set(name) & set('∬∽∫') != symbols:
            continue
        if direct is not None and direct in known:
            selected.add(direct)
        elif scene is not None:
            mapped = official_season(scene, known, episodes)
            if mapped is not None:
                selected.add(mapped)
    return selected


# ------------------------------------------------------------
# Comprueba numeración de vídeos cuando todos ofrecen episodio legible. No
# mezcla números relativos/absolutos para fabricar una coincidencia. Duplicados
# y secuencias ajenas fallan; nombres sin número no ocultan contradicciones de
# otros archivos ni se convierten en evidencia propia.
# Sin I/O; usa catálogo ya acreditado del mismo ID para contraste únicamente.
# ------------------------------------------------------------
def compatible_files(names, number, episodes):
    numbers = []
    for name in names:
        explicit = list(_EPISODE.finditer(name))
        generic = list(re.finditer(r'(?:^|[ _-])([0-9]{1,3})(?:v[0-9]+)?(?=[ _\[.(]|$)', name, re.I))
        if len(explicit) > 1:
            return False
        if explicit:
            numbers.append(int(explicit[0].group(2)))
        elif generic:
            numbers.append(int(generic[-1].group(1)))
    if len(set(numbers)) != len(numbers):
        return False
    rows = [row for row in episodes if row['season_number'] == number]
    options = [{row.get(field) for row in rows if row.get(field) is not None}
               for field in ('episode_number', 'absolute_number', 'scene_episode_number', 'scene_absolute_number')]
    return any(set(numbers) <= allowed for allowed in options)


# ------------------------------------------------------------
# Contrasta una lista completa de vídeos numerados con la biblioteca Sonarr.
# Devuelve la única temporada cubierta si todos los vídeos aportan números
# legibles, distintos y encajan en una sola numeración de catálogo. Si la misma
# secuencia podría ser un fragmento de otra temporada, devuelve None.
# Solo se usa en ausencia de alias, declaración o alcance acreditado. Sin I/O.
# ------------------------------------------------------------
def season_from_complete_numbering(names, normal_seasons, episodes):
    if len(names) < 2:
        return None
    numbers = set()
    for name in names:
        stem = _FILE_DECORATION.sub(' ', PurePosixPath(name).stem).strip()
        match = _TAIL_EPISODE.search(stem)
        if match is None or int(match[1]) < 1:
            return None
        numbers.add(int(match[1]))
    if len(numbers) != len(names):
        return None
    plausible, complete = set(), set()
    for season in normal_seasons:
        rows = [row for row in episodes if row['season_number'] == season and row['episode_number'] > 0]
        for field in ('episode_number', 'absolute_number', 'scene_episode_number', 'scene_absolute_number'):
            known = {row.get(field) for row in rows} - {None}
            if numbers <= known:
                plausible.add(season)
                if numbers == known and len(rows) == len(numbers):
                    complete.add(season)
    return next(iter(complete)) if len(plausible) == 1 and complete else None


# ------------------------------------------------------------
# Resuelve UNA temporada tras identidad usando catálogo local, scopes y snapshot.
# No hace HTTP ni SQL ni inventa S01 por recuento entre varias temporadas iguales.
# Contradicciones, rangos, mezclas y packs parciales quedan-1/revisión: el contrato
# actual no representa cobertura parcial como pack completo. S00 requiere evidencia
# de contenido especial+catálogo. Manuales/acreditación/transacción son del caller.
# Cantidad de archivos solo corrobora. Una secuencia completa de números
# compatible con una única temporada también puede acreditarla.
# hint es evidencia local del foro verificada por el caller; atraviesa las mismas
# guardas de contradicción, numeración y cobertura, nunca elude el catálogo.
# ------------------------------------------------------------
def resolve_season(title, description, *, seasons, episodes, aliases=(), files=None, hint=None):
    normalized = normalize_release(title, description)
    regular, extras, specials, file_seasons = video_evidence(files)
    counts = {}
    for episode in episodes:
        number = episode['season_number']
        if episode['episode_number'] > 0:
            counts[number] = counts.get(number, 0) + 1
    known = set(seasons)
    videos = len(regular) + len(specials)
    if normalized.needs_review or len(file_seasons) > 1 or regular and specials:
        return SeasonResolution(-1, 'conflicto_o_contenido_mixto', True, videos, len(extras))
    special_release = bool(_SPECIAL.search(title) or re.match(r'^\s*(?:OVA|OAD|pel[ií]cula)\b', description, re.I))
    if special_release or specials and not regular:
        valid = (0 in known and bool(counts.get(0)) and not file_seasons
                 and normalized.decision.parsed_season in (-1, 0) and hint in (None, 0))
        return SeasonResolution(0 if valid else -1, 'especial_catalogado' if valid else 'especial_sin_equivalencia',
                                not valid, videos, len(extras))
    evidence = set(alias_seasons(title, aliases, known, episodes))
    if hint is not None:
        if type(hint) is not int or hint not in known:
            return SeasonResolution(-1, 'foro_sin_equivalencia', True, videos, len(extras))
        evidence.add(hint)
    declared = normalized.decision.parsed_season
    for number in ({declared} if declared >= 0 else set()) | file_seasons:
        mapped = official_season(number, known, episodes)
        if mapped is None:
            return SeasonResolution(-1, 'numeracion_sin_equivalencia', True, videos, len(extras))
        evidence.add(mapped)
    if len(evidence) > 1:
        return SeasonResolution(-1, 'evidencias_incompatibles', True, videos, len(extras))
    if evidence:
        number = next(iter(evidence))
        if number > 0 and not regular and release_coverage_root(title) is not None:
            return SeasonResolution(-1, 'parte_sin_archivos_verificables', True, videos, len(extras))
        if number > 0 and files is not None and regular and counts.get(number) and len(regular) != counts[number]:
            return SeasonResolution(-1, 'pack_parcial_o_sobrantes', True, videos, len(extras))
        if regular and counts.get(number) and not compatible_files(regular, number, episodes):
            return SeasonResolution(-1, 'archivos_incompatibles', True, videos, len(extras))
        return SeasonResolution(number, 'evidencia_contrastada', False, videos, len(extras))
    normal = known - {0}
    if normal == {1} and regular and counts.get(1) == len(regular) and compatible_files(regular, 1, episodes):
        return SeasonResolution(1, 'unica_temporada_y_archivos_compatibles', False, videos, len(extras))
    if len(normal) > 1:
        number = season_from_complete_numbering(regular, normal, episodes)
        if number is not None:
            return SeasonResolution(number, 'temporada_completa_por_numeracion', False, videos, len(extras))
    return SeasonResolution(-1, 'sin_evidencia_suficiente', False, videos, len(extras))
