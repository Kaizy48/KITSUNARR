"""Resolución local de temporada: evidencia del release contrastada con Sonarr."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from os.path import commonprefix
from pathlib import PurePosixPath
import json
import re

from services.metadata.identity import title_key, identity_title, release_coverage_root, release_part_number
from services.metadata.normalization import normalize_release

_VIDEO = re.compile(r'\.(?:mkv|mp4|avi|webm|m4v|ts|m2ts|ogm|mov|mpg|mpeg|wmv|flv|3gp)$', re.I)
_AUDIO = re.compile(r'\.(?:mka|m4a|aac|ac3|eac3|dts|dtshd|flac|wav|mp3|ogg|opus|wma|aiff)$', re.I)
_AUXILIARY = re.compile(r'\.(?:srt|ass|ssa|sub|idx|txt|nfo|sfv|md5|sha256|cue|log|jpg|jpeg|png|webp|gif)$', re.I)
_EXTRA = re.compile(r'(?<![a-z0-9])(?:ncop\d{0,2}|nced\d{0,2}|op\d{0,2}|ed\d{0,2}|opening|ending|menu|trailer|preview'
                    r'|creditless|teatro|omake|recap|resumen|pv\d{0,2}|cm\d{0,2})(?![a-z0-9])', re.I)
# Episodio intermedio de resumen («17.5», «11.5»): número decimal .5 al final del nombre.
_HALF_EPISODE = re.compile(r'(?:^|[\s_-])[0-9]{1,3}\.5(?:v[0-9]+)?\s*$')
# Rango de episodios declarado en el título de un arco: «[052-064]», «[060~080]».
_TITLE_RANGE = re.compile(r'\[\s*([0-9]{1,4})\s*[-~–]\s*([0-9]{1,4})\s*\]')
_CHECKSUM = re.compile(r'\[[a-f0-9]{7,8}\]|\([a-f0-9]{7,8}\)', re.I)
_SPECIAL = re.compile(r'(?<!\w)(?:ova|oad|specials?|especial(?:es)?|movie|pelicula)(?!\w)|β'
                      r'|(?<![a-z0-9])sp[0-9]{1,2}(?![0-9])', re.I)
_EPISODE = re.compile(r'(?<!\w)S([0-9]{1,4})E([0-9]{1,4})(?![0-9])', re.I)
# Notación temporada x episodio (`1x01`). Temporada de una o dos cifras y episodio
# de dos o tres para no confundirla con resoluciones (`1920x1080`) ni codecs.
_CROSS_EPISODE = re.compile(r'(?<![\w.])([0-9]{1,2})x([0-9]{2,3})(?![0-9a-z])', re.I)
_TAIL_EPISODE = re.compile(r'(?:\s|_)([0-9]{1,4})(?:v[0-9]+)?$', re.I)
_FILE_DECORATION = re.compile(r'\[[^\]]*\]|\([^()]*\)')
# Margen de husos horarios/hora de emisión al comparar fecha de ficha y de episodio.
_AIR_MARGIN = timedelta(days=1)


@dataclass(frozen=True)
class SeasonResolution:
    number: int = -1
    reason: str = 'sin_evidencia'
    review: bool = False
    videos: int = 0
    extras: int = 0
    # Rango de episodios de `number` cubierto por una parte de temporada; None = completa.
    start: int | None = None
    end: int | None = None


# ------------------------------------------------------------
# Reconoce SOLO listas observadas no vacías de audio y auxiliares conocidos.
# Ausencia, lista corrupta, archivos comprimidos/desconocidos o cualquier vídeo
# conservan elegibilidad: no prueban audio-only. Puro, máximo 5000 rutas; no abre
# archivos ni elimina identidad/temporada descriptiva de la biblioteca.
# La usan: audio_only_snapshot y resolve_season.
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
# Analiza hasta 5000 rutas observadas (None significa no observado). Separa vídeos,
# extras reconocibles y contenido especial, conservando marcadores de episodio.
# No abre archivos ni deduce duración; devuelve listas acotadas, nunca ignora
# vídeos sobrantes como si fueran automáticamente OP/ED. Excluye checksums del
# análisis semántico; un episodio SxxExx o NxNN positivo prevalece ante su título
# Ending y, con temporada positiva, ante palabras como «especial» del título del
# episodio.
# Ambas notaciones aportan su temporada al conjunto devuelto.
# Un episodio decimal «N.5» (resumen intermedio) cuenta como especial y
# créditos limpios, «teatro», omake, recap, PV o CM como extras, y «SPnn» como especial:
# no rompen la cobertura.
# Entrada inválida falla; nombres devueltos permanecen intactos.
# Usa: patrones _EPISODE, _CROSS_EPISODE, _SPECIAL y _EXTRA. La usan: resolve_season, forum_resolution.anchor_video_coverage y apply_forum.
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
        numbered_episode = numbered_episode or any(int(m.group(2)) > 0 for m in _CROSS_EPISODE.finditer(semantic))
        extra = _EXTRA.search(semantic)
        if extra and extra.group().casefold() in ('opening', 'ending', 'menu', 'trailer', 'preview'):
            numbered_episode = numbered_episode or bool(re.search(r'\s[-_]\s*[0-9]{1,3}(?:v[0-9]+)?\s*[-_]',
                semantic[:extra.start()], re.I))
        explicit_regular = any(int(m.group(1)) > 0 and int(m.group(2)) > 0
            for m in (*_EPISODE.finditer(semantic), *_CROSS_EPISODE.finditer(semantic)))
        half = _HALF_EPISODE.search(_FILE_DECORATION.sub(' ', PurePosixPath(semantic).stem).strip())
        if half and not explicit_regular:
            specials.append(name)
        elif extra and not numbered_episode:
            extras.append(name)
        elif _SPECIAL.search(semantic) and not explicit_regular:
            specials.append(name)
        else:
            regular.append(name)
            seasons.update(int(m.group(1)) for m in _EPISODE.finditer(path))
            seasons.update(int(m.group(1)) for m in _CROSS_EPISODE.finditer(semantic))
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
# Variantes Season 2/2ndSeason coinciden solo con marcador explícito equivalente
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


_GENERIC_NUMBER = re.compile(r'(?:^|[ _-])([0-9]{1,3})(?:v[0-9]+)?(?=[ _\[.(]|$)', re.I)


# ------------------------------------------------------------
# Número de episodio legible de un nombre de vídeo. SxxExx y NxNN son explícitos;
# el número genérico se busca primero sin corchetes ni paréntesis (`(EAC3 2.0)` no
# es episodio 2) y solo si ahí no aparece en el nombre completo (`[01]`).
# Devuelve int, None si no hay número o False si hay dos explícitos. Puro.
# La usan: compatible_files, _split_episode_zero, _season_part y _audio_as_videos.
# ------------------------------------------------------------
def episode_number(name):
    explicit = [*_EPISODE.finditer(name), *_CROSS_EPISODE.finditer(_CHECKSUM.sub('', name))]
    if len(explicit) > 1:
        return False
    if explicit:
        return int(explicit[0].group(2))
    stem = _FILE_DECORATION.sub(' ', PurePosixPath(name).stem)
    generic = list(_GENERIC_NUMBER.finditer(stem)) or list(_GENERIC_NUMBER.finditer(name))
    return int(generic[-1].group(1)) if generic else None


# ------------------------------------------------------------
# Comprueba numeración de vídeos cuando todos ofrecen episodio legible. No
# mezcla números relativos/absolutos para fabricar una coincidencia. Duplicados
# y secuencias ajenas fallan; nombres sin número no ocultan contradicciones de
# otros archivos ni se convierten en evidencia propia.
# El número de cada nombre lo extrae episode_number (explícito o genérico).
# Sin I/O; usa catálogo ya acreditado del mismo ID para contraste únicamente.
# Usa: episode_number. La usa: _regular_season.
# ------------------------------------------------------------
def compatible_files(names, number, episodes):
    numbers = []
    for name in names:
        found = episode_number(name)
        if found is False:
            return False
        if found is not None:
            numbers.append(found)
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
# Año de la obra observado en el primer post del foro (tracker_metadata_json.forum.work_year), o None
# si falta, es inválido o el JSON no se puede leer. Sin I/O; límite de tamaño como los archivos.
# Usa: json.loads sobre tracker_metadata_json. La usan: identity_store.normalized_decision y
# forum_resolution.apply_forum.
# ------------------------------------------------------------
def forum_work_year(torrent):
    raw = getattr(torrent, 'tracker_metadata_json', None) if torrent is not None else None
    if not isinstance(raw, str) or len(raw) > 1024 * 1024:
        return None
    try:
        forum = json.loads(raw).get('forum') or {}
    except (ValueError, AttributeError):
        return None
    year = forum.get('work_year') if isinstance(forum, dict) else None
    return year if type(year) is int else None


# ------------------------------------------------------------
# (año, minutos) de la obra de un hilo verificado que declara un solo episodio, o None. Los
# minutos son None si el hilo no los da. Con más episodios, año y duración no describen un
# especial concreto. Recibe tracker_metadata_json; sin I/O, con límite de tamaño.
# La usan: identity_store (normalized_decision y prepare_identity), forum_resolution.apply_forum
# y RecentUploads.match.
# ------------------------------------------------------------
def forum_single_work(raw):
    if not isinstance(raw, str) or len(raw) > 1024 * 1024:
        return None
    try:
        forum = json.loads(raw).get('forum')
    except (ValueError, AttributeError):
        return None
    if not isinstance(forum, dict) or forum.get('verified') is not True or forum.get('episode_count') != 1:
        return None
    year, minutes = forum.get('work_year'), forum.get('episode_minutes')
    return (year, minutes if type(minutes) is int else None) if type(year) is int else None


# ------------------------------------------------------------
# Fecha (date) de un valor de catálogo/snapshot: date, datetime o texto ISO.
# Devuelve None si falta o es ilegible; nunca inventa una fecha. Puro.
# La usan: _aired_seasons y _season_of_year.
# ------------------------------------------------------------
def _as_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


# ------------------------------------------------------------
# Temporadas normales con algún episodio ya emitido en la fecha de publicación de la
# ficha (con margen de husos horarios). Devuelve None si falta la fecha de
# publicación o algún episodio de esas temporadas carece de fecha: sin datos no se
# descarta ninguna temporada. Puro, sin I/O.
# Usa: _as_date. La usa: _regular_season.
# ------------------------------------------------------------
def _aired_seasons(normal, episodes, published):
    when = _as_date(published)
    if when is None:
        return None
    aired = set()
    for season in normal:
        dates = [_as_date(row.get('air_date')) for row in episodes
                 if row['season_number'] == season and row['episode_number'] > 0]
        if not dates or None in dates:
            return None
        if min(dates) <= when + _AIR_MARGIN:
            aired.add(season)
    return aired


# ------------------------------------------------------------
# Única temporada normal cuyo primer episodio se emitió el año de la obra declarado en el foro
# (`work_year` del primer post). Dos temporadas estrenadas ese año, fechas ausentes o año inválido
# devuelven None. Puro, sin I/O.
# Usa: _as_date. La usa: _regular_season.
# ------------------------------------------------------------
def _season_of_year(normal, episodes, work_year):
    if type(work_year) is not int or not 1900 <= work_year <= 2100:
        return None
    matches = set()
    for season in normal:
        dates = [_as_date(row.get('air_date')) for row in episodes
                 if row['season_number'] == season and row['episode_number'] > 0]
        if not dates or None in dates:
            return None
        if min(dates).year == work_year:
            matches.add(season)
    return next(iter(matches)) if len(matches) == 1 else None


# ------------------------------------------------------------
# Bloques de emisión de una temporada normal según las marcas finaleType de Sonarr:
# cada episodio marcado (mitad de temporada, temporada o serie) cierra un bloque.
# Devuelve listas de filas ordenadas por episodio; sin marcas intermedias queda un
# único bloque (la temporada entera). Puro, sin I/O.
# La usan: _season_part y _declared_cour.
# ------------------------------------------------------------
def season_blocks(number, episodes):
    rows = sorted((row for row in episodes if row['season_number'] == number and row['episode_number'] > 0),
                  key=lambda row: row['episode_number'])
    blocks, current = [], []
    for row in rows:
        current.append(row)
        if row.get('finale_type'):
            blocks.append(current)
            current = []
    if current:
        blocks.append(current)
    return blocks


# ------------------------------------------------------------
# Parte de temporada cubierta por los vídeos: devuelve (primer, último) episodio de
# la temporada `number` o None. Exige al menos dos vídeos con número legible, sin
# duplicados, y que el conjunto coincida EXACTAMENTE con un bloque de emisión
# (season_blocks), por numeración relativa o absoluta. Si el título declara la parte
# N, solo vale el bloque N, y una numeración 1..k que reinicia en esa parte se
# traduce a su bloque. Sin marcas de mitad de temporada no hay partes: un pack
# parcial sin bloques que lo respalden sigue sin temporada. Puro, sin I/O.
# Usa: episode_number, season_blocks. La usan: _regular_season y _declared_cour.
# ------------------------------------------------------------
def _season_part(regular, number, episodes, part=None):
    numbers = [episode_number(name) for name in regular]
    if len(numbers) < 2 or any(type(value) is not int for value in numbers) or len(set(numbers)) != len(numbers):
        return None
    numbers = set(numbers)
    blocks = season_blocks(number, episodes)
    if len(blocks) < 2:
        return None
    matches = []
    for index, block in enumerate(blocks, 1):
        relative = {row['episode_number'] for row in block}
        absolute = {row.get('absolute_number') for row in block}
        restarted = set(range(1, len(block) + 1)) if part == index else None
        if numbers in (relative, absolute, restarted):
            matches.append((index, block))
    if part is not None:
        matches = [item for item in matches if item[0] == part]
    if len(matches) != 1:
        return None
    block = matches[0][1]
    return block[0]['episode_number'], block[-1]['episode_number']


# ------------------------------------------------------------
# Temporada N del fansub que Sonarr emite como el bloque N de una sola temporada (dos
# cours bajo S01): sin temporada oficial N, busca las temporadas normales con al menos
# N bloques cuyo bloque N coincide EXACTAMENTE con los vídeos (relativa, absoluta o
# reiniciada 1..k). Exige N ≥ 2 y un único candidato; devuelve (temporada, primer,
# último) o None. El caller solo la consulta si el título no declara otra parte. Puro.
# Usa: season_blocks, _season_part. La usa: _regular_season.
# ------------------------------------------------------------
def _declared_cour(regular, number, known, episodes):
    if type(number) is not int or number < 2:
        return None
    found = []
    for season in sorted(known - {0}):
        if len(season_blocks(season, episodes)) >= number:
            covered = _season_part(regular, season, episodes, number)
            if covered is not None:
                found.append((season, *covered))
    return found[0] if len(found) == 1 else None


# Palabras genéricas que no identifican un especial concreto: se quitan del inicio del título
# del episodio S00 antes de compararlo (películas, OVA, especiales, artículos).
_SPECIAL_FILLER = frozenset(('the', 'movie', 'film', 'gekijouban', 'gekijoban', 'ova', 'oad', 'special',
                             'specials', 'especial', 'pelicula', 'la', 'el'))
# Resúmenes y programas previos: comparten año y duración con un OVA sin serlo.
_RECAP = re.compile(r'(?<!\w)(?:recap|summary|digest|omnibus|resumen|pre-?air)(?!\w)', re.I)
# Palabras que, solas o con un número, describen cualquier episodio y no uno concreto.
_EPISODE_WORDS = frozenset(('episode', 'episodio', 'ep', 'capitulo', 'part', 'parte', 'vol', 'volume', 'volumen'))


# ------------------------------------------------------------
# Parte distintiva del título de un episodio S00: clave normalizada sin el nombre de la serie
# (o alias) al inicio ni palabras genéricas iniciales. Solo vale si conserva al menos dos
# palabras y ocho caracteres, y alguna que no sea un número ni «episodio» o similar; si no,
# devuelve None (demasiado genérica para identificar).
# Puro. Usa: title_key. La usa: special_episode.
# ------------------------------------------------------------
def _special_core(value, name_keys):
    try:
        key = title_key(value) if isinstance(value, str) else ''
    except ValueError:
        return None
    changed = True
    while changed and key:
        changed = False
        for name in name_keys:
            if name and (key == name or key.startswith(name + ' ')):
                key, changed = key[len(name):].strip(), True
        words = key.split()
        while words and words[0] in _SPECIAL_FILLER:
            words, changed = words[1:], True
        key = ' '.join(words)
    words = key.split()
    distinctive = any(not word.isdecimal() and word not in _EPISODE_WORDS for word in words)
    return key if len(words) >= 2 and len(key) >= 8 and distinctive else None


# ------------------------------------------------------------
# Episodio S00 concreto de un especial de un solo vídeo, por coincidencia segura con el
# catálogo de Sonarr. Dos vías directas: (1) el archivo trae S00Exx y ese episodio existe;
# (2) la parte distintiva del título de un único episodio S00 aparece, con límites de palabra,
# en el título de la ficha o en el nombre del vídeo. Si varias coinciden se queda la más
# específica (la que contiene a las demás). Sin ninguna, `work` (año y duración del hilo)
# puede señalar un único episodio; si hay varios títulos posibles, solo decide entre ellos.
# Si las vías discrepan o queda más de una, None: el especial no se publica como S00 entero
# y queda para revisión (IA o manual).
# Usa: _special_core, special_by_work, title_key, identity_title, _EPISODE, _CHECKSUM. La usan: resolve_season y
# special_pack.
# ------------------------------------------------------------
def special_episode(title, videos, episodes, names=(), work=None):
    if len(videos) != 1:
        return None
    specials = {row['episode_number']: row.get('title') for row in episodes
                if row['season_number'] == 0 and row['episode_number'] > 0}
    if not specials:
        return None
    declared = {int(m.group(2)) for m in _EPISODE.finditer(videos[0]) if int(m.group(1)) == 0}
    explicit = next(iter(declared)) if len(declared) == 1 and next(iter(declared)) in specials else None
    name_keys = sorted({key for key in (_safe_key(name) for name in names) if key}, key=len, reverse=True)
    texts = [_safe_key(identity_title(title) or ''), _safe_key(_CHECKSUM.sub(' ', PurePosixPath(videos[0]).stem))]
    texts = [f' {text} ' for text in texts if text]
    matches = {}
    for number, label in specials.items():
        core = _special_core(label, name_keys)
        if core and any(f' {core} ' in text for text in texts):
            matches[number] = core
    specific = {number for number, core in matches.items()
                if not any(other != core and core in other for other in matches.values())}
    by_title = next(iter(specific)) if len(specific) == 1 else None
    if explicit is not None and by_title is not None and explicit != by_title:
        return None
    if explicit is None and by_title is None:
        found = special_by_work(work, episodes) if work and not declared else None
        return found if not specific or found in specific else None
    return explicit if explicit is not None else by_title


# ------------------------------------------------------------
# True si dos duraciones en minutos son la misma obra: hasta 3 minutos o un 15 % de diferencia
# (créditos, redondeos). Pura. La usa: special_by_work.
# ------------------------------------------------------------
def _same_length(left, right):
    return abs(left - right) <= max(3, right * .15)


# ------------------------------------------------------------
# Episodio S00 que corresponde a una obra de un solo episodio por año y duración, o None.
# `work` es (año, minutos o None). Con un único especial en la serie basta el mismo año, si
# las duraciones conocidas no se contradicen. Con varios, solo uno puede tener esa duración y
# un año igual o contiguo, y su año debe coincidir exactamente: el foro y Sonarr a veces
# fechan distinto y un vecino igual de largo lo haría dudoso. Un especial sin fecha o sin
# duración no se puede descartar, así que también bloquea. Un resumen nunca se elige.
# Pura. Usa: _as_date, _same_length, _RECAP. La usan: special_episode y
# CatalogService.prepare_series.
# ------------------------------------------------------------
def special_by_work(work, episodes):
    year, minutes = work
    rows = [row for row in episodes if row['season_number'] == 0 and row['episode_number'] > 0]
    if type(year) is not int or len(rows) > 1 and minutes is None:
        return None
    near = []
    for row in rows:
        aired, length = _as_date(row.get('air_date')), row.get('runtime')
        if (aired is None or abs(aired.year - year) <= 1) and (
                None in (length, minutes) or _same_length(minutes, length)):
            near.append((row, aired, length))
    if len(near) != 1:
        return None
    row, aired, length = near[0]
    if aired is None or aired.year != year or len(rows) > 1 and length is None or _RECAP.search(row.get('title') or ''):
        return None
    return row['episode_number']


# ------------------------------------------------------------
# Rango S00 (inicio, fin) de un pack de especiales, o None. Cada vídeo debe identificar por sí
# solo su episodio (special_episode con el nombre del archivo, no con el título de la ficha),
# sin repetidos ni huecos: un rango con huecos anunciaría a Sonarr episodios que no están.
# `by_title` False exige S00Exx en todos los archivos. Pura. Depende de special_episode,
# _EPISODE y _CHECKSUM. La usa: resolve_season.
# ------------------------------------------------------------
def special_pack(videos, episodes, names=(), *, by_title=True):
    if len(videos) < 2:
        return None
    if not by_title and not all(any(int(m.group(1)) == 0 for m in _EPISODE.finditer(_CHECKSUM.sub(' ', name)))
                                for name in videos):
        return None
    numbers = [special_episode('', [name], episodes, names) for name in videos]
    if None in numbers or len(set(numbers)) != len(numbers):
        return None
    start, end = min(numbers), max(numbers)
    return (start, end) if end - start + 1 == len(numbers) else None


# ------------------------------------------------------------
# title_key tolerante: texto fuera de contrato o no textual devuelve cadena vacía en lugar de
# fallar, para comparar nombres observados sin abortar la resolución. Puro.
# Usa: title_key. La usan: special_episode y season_spans.
# ------------------------------------------------------------
def _safe_key(value):
    try:
        return title_key(value) if isinstance(value, str) and value.strip() else ''
    except ValueError:
        return ''


# Sufijos de idioma de una pista antes de la extensión (`.es-419`, `.es-ES`, `.lat`): se quitan para
# que el número de episodio no se confunda con el código regional.
_AUDIO_LANGUAGE = re.compile(r'(?:\.[a-z]{2,3}(?:-[a-z0-9]{2,4})?)+(?=\.mkv$)', re.I)


# ------------------------------------------------------------
# Audio externo visto como vídeos para resolver su temporada con las mismas reglas: cada pista
# de audio pasa a extensión de vídeo sin sufijo de idioma y, si varias pistas comparten número de episodio (idiomas
# distintos del mismo capítulo), se conserva una por número. Los auxiliares se descartan. La
# temporada resultante es descriptiva: Torznab nunca publica audio externo. Puro.
# Usa: episode_number, _AUDIO, _AUDIO_LANGUAGE. La usa: resolve_season.
# ------------------------------------------------------------
def _audio_as_videos(files):
    proxied, seen = [], set()
    for entry in files:
        path = entry.get('path') if isinstance(entry, dict) else None
        if not isinstance(path, str) or not _AUDIO.search(path):
            continue
        video = _AUDIO_LANGUAGE.sub('', _AUDIO.sub('.mkv', path))
        number = episode_number(PurePosixPath(video.replace('\\', '/')).name)
        key = number if type(number) is int else video
        if key in seen:
            continue
        seen.add(key)
        proxied.append(dict(entry, path=video))
    return proxied


# ------------------------------------------------------------
# Separa un único vídeo regular numerado 00 (prólogo/episodio 0 de los packs
# 00–12 / 00–25) para tratarlo como contenido especial del pack. Si hay más de un
# 00 o ningún otro vídeo, no toca nada. Devuelve (regulares, especiales). Puro.
# Usa: episode_number. La usa: resolve_season.
# ------------------------------------------------------------
def _split_episode_zero(regular, specials):
    zeros = [name for name in regular if episode_number(name) == 0]
    if len(zeros) != 1 or len(regular) < 2:
        return regular, specials
    return [name for name in regular if name not in zeros], [*specials, *zeros]


# ------------------------------------------------------------
# Rango contiguo de episodios de la temporada `number` que cubren los vídeos: devuelve
# (primer, último) episodio relativo o None. Exige al menos dos vídeos con número legible,
# sin duplicados ni huecos, contenidos enteros en la temporada por numeración relativa
# o, si no, por numeración absoluta de Sonarr (que se traduce a relativa y debe seguir
# siendo contigua). Sirve para arcos; nunca cruza dos temporadas.
# Puro, sin I/O. Usa: episode_number. La usa: _range_without_declaration.
# ------------------------------------------------------------
def _contiguous_range(regular, number, episodes):
    numbers = [episode_number(name) for name in regular]
    if len(numbers) < 2 or any(type(value) is not int for value in numbers) or len(set(numbers)) != len(numbers):
        return None
    numbers = sorted(numbers)
    if numbers[-1] - numbers[0] + 1 != len(numbers):
        return None
    rows = [row for row in episodes if row['season_number'] == number and row['episode_number'] > 0]
    relative = {row['episode_number'] for row in rows}
    if set(numbers) <= relative:
        return numbers[0], numbers[-1]
    by_absolute = {row.get('absolute_number'): row['episode_number'] for row in rows if row.get('absolute_number')}
    if set(numbers) <= set(by_absolute):
        mapped = sorted(by_absolute[value] for value in numbers)
        if mapped[-1] - mapped[0] + 1 == len(mapped):
            return mapped[0], mapped[-1]
    return None


# ------------------------------------------------------------
# Temporada completa con vídeos sobrantes: los vídeos numerados dentro de la temporada
# `number` la cubren EXACTAMENTE (sin duplicados) y el resto no lleva número de esa
# temporada (sin número legible o fuera de rango). Los sobrantes no pueden superar la
# mitad de la temporada: un pack con más material ajeno que episodios no se acredita.
# Solo se usa con temporada ya acreditada por otra evidencia. Puro, sin I/O.
# Usa: episode_number. La usa: _regular_season.
# ------------------------------------------------------------
def _season_with_extras(regular, number, episodes):
    full = {row['episode_number'] for row in episodes if row['season_number'] == number and row['episode_number'] > 0}
    if not full:
        return False
    inside, leftover = [], 0
    for name in regular:
        found = episode_number(name)
        if found is False:
            return False
        if type(found) is int and found in full:
            inside.append(found)
        else:
            leftover += 1
    return len(inside) == len(set(inside)) and set(inside) == full and 0 < leftover <= len(full) // 2


# Número de episodio al principio del resto de un nombre, con un capítulo doble («149-150»,
# «026 - 027») o medio («135,5») opcional.
_SERIAL = re.compile(r'\s*(?P<first>[0-9]{1,4})(?:v[0-9]+)?(?:(?P<half>[.,]5)|[\s_~&+-]*[_~&+-][\s_~&+-]*(?P<second>[0-9]{1,4}))?(?![0-9])')


# ------------------------------------------------------------
# Números de episodio de una serie de archivos, leídos justo detrás del texto que comparten
# todos los regulares: así un número del título del episodio no se confunde con el suyo. Un
# vídeo clasificado como extra o especial por una palabra de su título cuenta si sigue el
# mismo patrón. Un capítulo doble aporta los dos; uno medio (resumen) se ignora. Devuelve la
# lista, o None si algún regular no sigue el patrón. Pura. Depende de _SERIAL y _CHECKSUM.
# La usa: season_spans.
# ------------------------------------------------------------
def _serial_numbers(regular, others=()):
    stems = [_CHECKSUM.sub('', PurePosixPath(name).stem) for name in regular]
    prefix = commonprefix(stems).rstrip('0123456789')
    if len(stems) < 2 or not prefix.strip():
        return None
    numbers = []
    for index, stem in enumerate([*stems, *(_CHECKSUM.sub('', PurePosixPath(name).stem) for name in others)]):
        match = _SERIAL.match(stem[len(prefix):]) if stem.startswith(prefix) else None
        if match is None:
            if index < len(stems):
                return None
            continue
        if match['half']:
            continue
        first, second = int(match['first']), int(match['second'] or 0)
        numbers += [first, second] if second == first + 1 else [first]
    return numbers


# ------------------------------------------------------------
# Temporadas normales que cubre un torrent que cruza varias, como [(temporada, inicio, fin)]
# en orden, o None si no las cruza o no es seguro. Cada vídeo regular da su episodio por
# SxxEyy o, si ninguno lo trae, por el número absoluto de Sonarr; en ese caso el título debe
# ser el de la serie (con un arco o rango como mucho) y coincidir con el rango declarado, y
# una numeración desde 1 que también cabría en una sola temporada no decide. Sin
# repetidos ni huecos dentro de cada temporada y sin saltarse ninguna intermedia.
# Solo describe la ficha en la WebUI: no acredita temporada ni cambia lo que recibe Sonarr. Pura.
# Usa: video_evidence, _serial_numbers, release_coverage_root, identity_title, _safe_key,
# _TITLE_RANGE, _EPISODE, _CROSS_EPISODE. La usa: presentation.attach_season_spans.
# ------------------------------------------------------------
def season_spans(title, files, episodes, names=()):
    if not files or audio_only(files):
        return None
    videos, extras, specials, _ = video_evidence(files)
    rows = [row for row in episodes if row['season_number'] > 0 and row['episode_number'] > 0]
    known = {(row['season_number'], row['episode_number']) for row in rows}
    marks = [{(int(m.group(1)), int(m.group(2))) for pattern in (_EPISODE, _CROSS_EPISODE)
              for m in pattern.finditer(_CHECKSUM.sub('', name))} for name in videos]
    if len(videos) < 2:
        return None
    if any(marks):
        if any(len(found) != 1 for found in marks):
            return None
        covered = [next(iter(found)) for found in marks]
    else:
        root = _safe_key(release_coverage_root(title) or identity_title(_TITLE_RANGE.sub(' ', title)).strip(' -–—:'))
        if not root or root not in {_safe_key(name) for name in names}:
            return None
        numbers = _serial_numbers(videos, [*extras, *specials])
        if not numbers:
            return None
        declared = _TITLE_RANGE.search(title)
        if declared and (min(numbers), max(numbers)) != (int(declared[1]), int(declared[2])):
            return None
        if min(numbers) == 1 and any(all((season, value) in known for value in numbers)
                                     for season in {season for season, _ in known}):
            return None
        absolute = {}
        for row in rows:
            if row.get('absolute_number'):
                absolute.setdefault(row['absolute_number'], []).append((row['season_number'], row['episode_number']))
        if any(len(absolute.get(value, ())) != 1 for value in numbers):
            return None
        covered = [absolute[value][0] for value in numbers]
    if len(set(covered)) != len(covered) or not set(covered) <= known:
        return None
    seasons = sorted({season for season, _ in covered})
    if len(seasons) < 2 or any(seasons[0] < season < seasons[-1] for season, _ in known if season not in seasons):
        return None
    spans = []
    for season in seasons:
        inside = [number for found, number in covered if found == season]
        if max(inside) - min(inside) + 1 != len(inside):
            return None
        spans.append((season, min(inside), max(inside)))
    return spans


# ------------------------------------------------------------
# Arco o pack parcial sin temporada declarada: el título, sin su sufijo de parte/arco,
# es exactamente el nombre de la serie o un alias, y los vídeos forman un rango contiguo
# que solo encaja en UNA temporada normal (relativa o absoluta). Si el título declara
# un rango «[a-b]», debe coincidir con los números de los vídeos; sin vídeos (lista de
# archivos ausente) no hay con qué contrastarlo y se abstiene. Una numeración 1..k
# que encaja en varias temporadas se abstiene, y también un arco cuyos números absolutos
# cruzan dos temporadas aunque una lectura relativa encaje en otra. Devuelve (temporada, inicio, fin) o None.
# Puro, sin I/O. Usa: _contiguous_range, episode_number, release_coverage_root,
# identity_title, title_key. La usa: _regular_season.
# ------------------------------------------------------------
def _range_without_declaration(title, regular, normal, episodes, names):
    root = title_key(release_coverage_root(title) or _TITLE_RANGE.sub(' ', identity_title(title)).strip(' -–—:'))
    if not root or root not in {title_key(name) for name in names if isinstance(name, str)}:
        return None
    numbers = [episode_number(name) for name in regular]
    declared = _TITLE_RANGE.search(title)
    if declared and (not numbers or any(type(value) is not int for value in numbers)
                     or (min(numbers), max(numbers)) != (int(declared[1]), int(declared[2]))):
        return None
    found = {(season, *covered) for season in sorted(normal)
             if (covered := _contiguous_range(regular, season, episodes)) is not None}
    # Números que existen como absolutos de la serie pero en varias temporadas: el arco
    # cruza temporadas y una lectura relativa en otra temporada sería una coincidencia.
    absolute = {row.get('absolute_number'): row['season_number'] for row in episodes
                if row['season_number'] in normal and row['episode_number'] > 0 and row.get('absolute_number')}
    if numbers and set(numbers) <= set(absolute) and len({absolute[value] for value in numbers}) > 1:
        return None
    return next(iter(found)) if len(found) == 1 else None


# ------------------------------------------------------------
# Resuelve UNA temporada tras identidad usando catálogo local, scopes y snapshot.
# No hace HTTP ni SQL ni inventa S01 por recuento entre varias temporadas iguales.
# Contradicciones, rangos y packs parciales quedan -1/revisión: el contrato
# actual no representa cobertura parcial como pack completo. S00 requiere evidencia
# de contenido especial+catálogo. Manuales/acreditación/transacción son del caller.
# Cantidad de archivos solo corrobora. Una secuencia completa de números
# compatible con una única temporada también puede acreditarla.
# hint es evidencia local del foro verificada por el caller; atraviesa las mismas
# guardas de contradicción, numeración y cobertura, nunca elude el catálogo.
# Modelo híbrido: un pack cuyos vídeos regulares
# cubren exactamente una temporada normal y el resto son especiales marcados
# (OVA/OAD/especial/β) o un único episodio 00 acredita esa temporada con motivo
# `temporada_con_especiales`; los especiales no cuentan para la cobertura. Si los
# regulares no cubren la temporada completa, o el título ya anuncia un especial
# (OVA/película), sigue siendo contenido mixto.
# published (fecha de la ficha) permite, sin otra evidencia, la temporada que era
# la única emitida al publicar si los archivos la cubren completa y compatible.
# work_year (año de la obra en el foro) permite igual la única temporada estrenada ese año.
# names (nombre y alias de la serie) habilita la parte sin temporada declarada.
# Una parte de temporada (bloque entre marcas finaleType) devuelve número y rango
# start/end; la publicación la presenta como SxxEaa-Ebb, nunca como pack completo.
# Un especial de un solo vídeo con coincidencia segura en el catálogo S00 lleva su episodio
# (`especial_con_episodio`, rango start=end); sin ella queda S00 sin episodio, que no se publica.
# single_work (año y duración de un hilo de una sola obra, forum_single_work) identifica ese
# episodio si el título no basta. Un especial heredado del foro (hint 0) solo vale para un
# vídeo: varios vídeos sin marca de especial son un arco o una temporada.
# Un pack de especiales cuyos vídeos identifican episodios S00 seguidos lleva ese rango
# (`especiales_con_rango`); sin marca de especial, solo si todos los archivos traen S00Exx.
# El audio externo se resuelve igual sobre sus pistas (_audio_as_videos), con motivo `audio_*`;
# esa temporada solo sirve para mostrarlo en la WebUI (Torznab no publica audio).
# forum_root: el hilo del foro de la ficha es la raíz del árbol de la serie (sin
# precuela). Sin otra evidencia, y si el título no declara temporada ni parte y el año de
# la obra coincide con el estreno de S1, acredita S1 con las mismas guardas de archivos.
# Un vídeo único sin marca de especial cuyo título nombra un episodio S00 concreto de
# Sonarr se publica como ese especial (película, OVA o edición sin la palabra «película»).
# Una temporada normal emitida lejos del año de la obra del foro se descarta (_work_year_check).
# Usa: audio_only, _audio_as_videos, video_evidence, _split_episode_zero, _regular_season, special_episode, special_pack,
# _work_year_check,
# normalize_release. La usan: identity_store.normalized_decision y forum_resolution (anchor_video_coverage, apply_forum).
# ------------------------------------------------------------
def resolve_season(title, description, *, seasons, episodes, aliases=(), files=None, hint=None, published=None,
                   work_year=None, names=(), forum_root=False, single_work=None):
    if files is not None and audio_only(files):
        found = resolve_season(title, description, seasons=seasons, episodes=episodes, aliases=aliases,
                               files=_audio_as_videos(files), hint=hint, published=published,
                               work_year=work_year, names=names, forum_root=forum_root, single_work=single_work)
        return SeasonResolution(found.number, 'audio_' + found.reason, found.review, 0, found.extras,
                                found.start, found.end)
    normalized = normalize_release(title, description)
    regular, extras, specials, file_seasons = video_evidence(files)
    regular, specials = _split_episode_zero(regular, specials)
    counts = {}
    for episode in episodes:
        number = episode['season_number']
        if episode['episode_number'] > 0:
            counts[number] = counts.get(number, 0) + 1
    known = set(seasons)
    videos = len(regular) + len(specials)
    if normalized.needs_review or len(file_seasons) > 1:
        return SeasonResolution(-1, 'conflicto_o_contenido_mixto', True, videos, len(extras))
    special_release = bool(_SPECIAL.search(title) or re.match(r'^\s*(?:OVA|OAD|pel[ií]cula)\b', description, re.I))
    mixed = bool(regular and specials)
    if hint == 0 and not special_release and not specials:
        if len(regular) != 1:
            return SeasonResolution(-1, 'foro_especial_sin_equivalencia', True, videos, len(extras))
        special_release = True
    if (0 in known and file_seasons <= {0} and normalized.decision.parsed_season in (-1, 0) and hint in (None, 0)):
        pack = special_pack([*regular, *specials], episodes, names,
                            by_title=not mixed and bool(special_release or specials))
        if pack is not None:
            return SeasonResolution(0, 'especiales_con_rango', False, videos, len(extras), *pack)
    if not mixed and (special_release or specials):
        valid = (0 in known and bool(counts.get(0)) and file_seasons <= {0}
                 and normalized.decision.parsed_season in (-1, 0) and hint in (None, 0))
        if valid:
            number = special_episode(title, [*regular, *specials], episodes, names, single_work)
            if number is not None:
                return SeasonResolution(0, 'especial_con_episodio', False, videos, len(extras), number, number)
        return SeasonResolution(0 if valid else -1, 'especial_catalogado' if valid else 'especial_sin_equivalencia',
                                not valid, videos, len(extras))
    if mixed and special_release:
        return SeasonResolution(-1, 'conflicto_o_contenido_mixto', True, videos, len(extras))
    if not mixed and len(regular) == 1 and 0 in known and counts.get(0) and not file_seasons - {0}:
        number = special_episode(title, regular, episodes, names)
        if number is not None:
            return SeasonResolution(0, 'especial_con_episodio', False, videos, len(extras), number, number)
    resolved = _regular_season(title, normalized, regular, files, file_seasons, known, counts, episodes, aliases,
                               hint, published, work_year, names, forum_root)
    if mixed:
        # Híbrido: una temporada normal completa, o una parte cubierta exactamente por los
        # vídeos regulares, admite especiales añadidos (OVA, 00, episodios N.5). La parte
        # debe estar declarada o no empezar en 1: un cour reiniciado sin «Parte N» es ambiguo.
        part = (resolved.start is not None and len(regular) == resolved.end - resolved.start + 1
                and (release_part_number(title) is not None or resolved.start > 1))
        if resolved.number > 0 and (part or resolved.start is None and len(regular) == counts.get(resolved.number)):
            return _work_year_check(SeasonResolution(resolved.number, 'temporada_con_especiales', False, videos,
                                                     len(extras), resolved.start, resolved.end), episodes, work_year)
        return SeasonResolution(-1, 'conflicto_o_contenido_mixto', True, videos, len(extras))
    return _work_year_check(SeasonResolution(resolved.number, resolved.reason, resolved.review, videos, len(extras),
                                             resolved.start, resolved.end), episodes, work_year)


# ------------------------------------------------------------
# Contraste final con el año de la obra del foro: una temporada normal (o su
# rango) cuyos episodios se emitieron lejos de ese año (fuera de primer año − 1 …
# último año + 1) no es la obra de la ficha aunque los archivos encajen (un spin-off
# con su propia S01E01-E13 que coincide en tamaño con la S1 de la serie madre). Sin
# año o sin fechas completas en Sonarr no contradice. Pura, sin I/O.
# Usa: _as_date. La usa: resolve_season.
# ------------------------------------------------------------
def _work_year_check(resolution, episodes, work_year):
    if resolution.number <= 0 or type(work_year) is not int:
        return resolution
    dates = [_as_date(row.get('air_date')) for row in episodes
             if row['season_number'] == resolution.number and row['episode_number'] > 0
             and (resolution.start is None or resolution.start <= row['episode_number'] <= resolution.end)]
    if not dates or None in dates or min(dates).year - 1 <= work_year <= max(dates).year + 1:
        return resolution
    return SeasonResolution(-1, 'año_de_obra_incompatible', True, resolution.videos, resolution.extras)


# ------------------------------------------------------------
# Núcleo de resolve_season sobre los vídeos regulares (especiales ya separados).
# Devuelve SeasonResolution sin recuento de vídeos/extras; el caller los añade.
# Mismas guardas: alias, foro, declaración y archivos deben coincidir en una sola
# temporada oficial; packs parciales o numeración ajena quedan en revisión.
# Un pack parcial que coincide con un bloque de emisión de Sonarr se acredita como parte
# de temporada con su rango (start/end), con o sin temporada declarada. Una temporada N del
# fansub que Sonarr no tiene se acepta si equivale al bloque N de una temporada (_declared_cour).
# Con temporada acreditada, un pack que la cubre con vídeos sobrantes (_season_with_extras)
# también se acredita; un pack parcial sin bloque exacto sigue sin publicarse. Sin evidencia, la
# raíz del árbol del foro (forum_root) lleva a S1 y un arco cuyo rango encaja en una sola
# temporada (_range_without_declaration) se publica como rango.
# Usa: alias_seasons, official_season, compatible_files, season_from_complete_numbering, _aired_seasons,
# _season_of_year, _season_part, _declared_cour, _part_without_declaration, _season_with_extras,
# _contiguous_range, _range_without_declaration, identity.release_coverage_root y
# identity.release_part_number. La usa: resolve_season.
# ------------------------------------------------------------
def _regular_season(title, normalized, regular, files, file_seasons, known, counts, episodes, aliases, hint, published,
                    work_year=None, names=(), forum_root=False):
    evidence = set(alias_seasons(title, aliases, known, episodes))
    if hint is not None:
        if type(hint) is not int or hint not in known:
            return SeasonResolution(-1, 'foro_sin_equivalencia', True)
        evidence.add(hint)
    declared = normalized.decision.parsed_season
    cour = None
    for number in ({declared} if declared >= 0 else set()) | file_seasons:
        mapped = official_season(number, known, episodes)
        if mapped is None:
            cour = (_declared_cour(regular, number, known, episodes)
                    if release_part_number(title) in (None, number) else None)
            if cour is None:
                return SeasonResolution(-1, 'numeracion_sin_equivalencia', True)
            mapped = cour[0]
        evidence.add(mapped)
    if len(evidence) > 1:
        return SeasonResolution(-1, 'evidencias_incompatibles', True)
    if cour is not None:
        return SeasonResolution(cour[0], 'temporada_del_fansub_como_parte', False, start=cour[1], end=cour[2])
    if evidence:
        number = next(iter(evidence))
        if number > 0 and not regular and release_coverage_root(title) is not None:
            return SeasonResolution(-1, 'parte_sin_archivos_verificables', True)
        if number > 0 and files is not None and regular and counts.get(number) and len(regular) != counts[number]:
            covered = _season_part(regular, number, episodes, release_part_number(title))
            if covered is not None:
                return SeasonResolution(number, 'parte_de_temporada', False, start=covered[0], end=covered[1])
            # Un pack parcial con temporada solo declarada NO se publica como rango: la
            # temporada del fansub puede no ser la de Sonarr y la numeración reiniciada de
            # un cour posterior parecería su inicio.
            if _season_with_extras(regular, number, episodes):
                return SeasonResolution(number, 'temporada_con_extras', False)
            return SeasonResolution(-1, 'pack_parcial_o_sobrantes', True)
        if regular and counts.get(number) and not compatible_files(regular, number, episodes):
            return SeasonResolution(-1, 'archivos_incompatibles', True)
        return SeasonResolution(number, 'evidencia_contrastada', False)
    normal = known - {0}
    if normal == {1} and regular and counts.get(1) == len(regular) and compatible_files(regular, 1, episodes):
        return SeasonResolution(1, 'unica_temporada_y_archivos_compatibles', False)
    if len(normal) > 1:
        number = season_from_complete_numbering(regular, normal, episodes)
        if number is not None:
            return SeasonResolution(number, 'temporada_completa_por_numeracion', False)
        aired = _aired_seasons(normal, episodes, published)
        if aired is not None and len(aired) == 1:
            number = next(iter(aired))
            if regular and counts.get(number) == len(regular) and compatible_files(regular, number, episodes):
                return SeasonResolution(number, 'unica_temporada_emitida_al_publicar', False)
        number = _season_of_year(normal, episodes, work_year)
        if number is not None and regular and counts.get(number) == len(regular) and compatible_files(regular, number, episodes):
            return SeasonResolution(number, 'temporada_por_ano_de_obra', False)
    part = _part_without_declaration(title, regular, normal, episodes, names)
    if part is not None:
        return SeasonResolution(part[0], 'parte_por_bloque_unico', False, start=part[1], end=part[2])
    if forum_root and 1 in normal and declared < 0 and release_part_number(title) is None and regular:
        first = [_as_date(row.get('air_date')) for row in episodes if row['season_number'] == 1 and row['episode_number'] > 0]
        if type(work_year) is int and first and None not in first and abs(min(first).year - work_year) <= 1:
            found = _regular_season(title, normalized, regular, files, file_seasons, known, counts, episodes, aliases,
                                    1, published, work_year, names)
            if found.number == 1:
                return SeasonResolution(1, 'foro_raiz_del_arbol', False, start=found.start, end=found.end)
    ranged = _range_without_declaration(title, regular, normal, episodes, names)
    if ranged is not None:
        return SeasonResolution(ranged[0], 'arco_por_rango', False, start=ranged[1], end=ranged[2])
    return SeasonResolution(-1, 'sin_evidencia_suficiente', False)


# ------------------------------------------------------------
# Sin temporada declarada ni otra evidencia: la única temporada normal en la que los
# vídeos forman exactamente un bloque de emisión (_season_part). Se abstiene si hay
# varias candidatas o si los números coinciden con una temporada COMPLETA de otra
# temporada (eso es una temporada entera, no una parte). Exige además que el título,
# sin sufijo de parte, sea exactamente el nombre de la serie o uno de sus alias
# (`names`): un subtítulo propio (montaje del director, película, spin-off) no es un
# bloque de emisión de la serie. Sin nombres se abstiene. Devuelve (temporada,
# inicio, fin) o None. Puro, sin I/O.
# Usa: _season_part, episode_number, release_part_number, release_coverage_root,
# identity_title, title_key. La usa: _regular_season.
# ------------------------------------------------------------
def _part_without_declaration(title, regular, normal, episodes, names):
    root = title_key(release_coverage_root(title) or identity_title(title))
    if not root or root not in {title_key(name) for name in names if isinstance(name, str)}:
        return None
    numbers = {episode_number(name) for name in regular}
    for season in normal:
        full = {row['episode_number'] for row in episodes if row['season_number'] == season and row['episode_number'] > 0}
        if full and numbers == full:
            return None
    part = release_part_number(title)
    found = [(season, covered) for season in sorted(normal)
             if (covered := _season_part(regular, season, episodes, part)) is not None]
    if len(found) != 1:
        return None
    season, covered = found[0]
    return season, covered[0], covered[1]
