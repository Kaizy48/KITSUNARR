"""Títulos de presentación: identidad vigente sin modificar snapshot del tracker."""

import json
import re
import unicodedata

_TECHNICAL = re.compile(
    r'(?i)(1080p|720p|2160p|1440p|4k|8k|x264|x265|h\.?264|h\.?265|hevc|av1|'
    r'blu-?ray|bdrip|bdremux|web-?dl|webrip|hdtv|dvd|audio\s*:|subs?\s*:|'
    r'flac|aac|ac3|dts|eac3|mp3|opus|mkv|mp4|avi|softsubs|hardsubs|hdr|dv)'
)
_GENERATED = re.compile(r'(?i)\[\s*(?:tvdb\s*[-:=]?\s*[^\]]*|S\d+)\s*\]')
_LABEL = re.compile(r'\s*(\[Union Fansub(?:\s*\|[^\]]+)?\])', re.IGNORECASE)
_DIMENSION = re.compile(r'(?<!\w)(\d{3,4})\s*[x×]\s*(\d{3,4})(?!\w)', re.IGNORECASE)
_TITLE_BLOCK = re.compile(r'\[([^\[\]]+)\]')
_SUBTITLE_LABEL = re.compile(r'^\s*(?:subs?|subtitles?|subt[ií]tulos?)\s*:\s*', re.IGNORECASE)
_INVALID_XML_TEXT = re.compile(r'[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]')
_VIDEO_HEIGHTS = {('1280', '720'), ('1920', '1080'), ('3840', '2160')}
_AUDIO_NAMES = {
    'japonés': 'Japanese', 'japones': 'Japanese',
    'castellano': 'Spanish', 'español': 'Spanish', 'español (castellano)': 'Spanish',
    'español (latino)': 'Latino', 'inglés': 'English',
    'coreano': 'Korean', 'chino': 'Chinese', 'portugués': 'Portuguese',
}
_SUBTITLE_NAMES = {
    'castellano': 'SUBESPCAST', 'espanol (castellano)': 'SUBESPCAST', 'esp-cast': 'SUBESPCAST',
    'latino': 'SUBESPLAT', 'espanol (latino)': 'SUBESPLAT', 'esp-lat': 'SUBESPLAT',
    'espanol': 'SUBESP', 'spanish': 'SUBESP',
    'ingles': 'SUBENG', 'english': 'SUBENG', 'eng': 'SUBENG',
    'aleman': 'SUBDEU', 'german': 'SUBDEU',
    'ruso': 'SUBRUS', 'russian': 'SUBRUS',
    'catalan': 'SUBCAT',
    'italiano': 'SUBITA', 'italian': 'SUBITA',
    'frances': 'SUBFRA', 'french': 'SUBFRA',
    'japones': 'SUBJPN', 'japanese': 'SUBJPN',
    'portugues': 'SUBPOR', 'portuguese': 'SUBPOR',
}
_SUBTITLE_MARKERS = {code.casefold(): code for code in _SUBTITLE_NAMES.values()}


# ------------------------------------------------------------
# Normaliza ID/temporada decimal opcionales sin bool/float/coerciones ambiguas.
# Devuelve entero no negativo Int32 o None; pura, sin I/O ni errores esperados.
# ------------------------------------------------------------
def marker_number(value):
    if type(value) is int:
        return value if 0 <= value <= 2**31 - 1 else None
    if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 10:
        number = int(value)
        return number if number <= 2**31 - 1 else None
    return None


# ------------------------------------------------------------
# Devuelve bloques técnicos del título sin confundir el prefijo tracker/fansub
# con codecs/idiomas. Entrada texto/None, lista nueva; solo regex, sin mutación.
# ------------------------------------------------------------
def technical_blocks(title):
    return [block for block in re.findall(r'\[[^\]]+\]', title or '')
        if _TECHNICAL.search(block) and not _LABEL.match(block)]


# ------------------------------------------------------------
# Nombre oficial listo para mostrar, manteniendo Unicode, puntuación y corchetes
# legítimos. Quita solo marcadores internos obsoletos; vacío/no texto devuelve None.
# Fuente debe ser maestro acreditado por el caller, no hipótesis ni traducción IA.
# ------------------------------------------------------------
def canonical_name(value):
    if not isinstance(value, str):
        return None
    return _GENERATED.sub('', value).strip() or None


# ------------------------------------------------------------
# Compone título de publicación con etiqueta tracker/fansub, nombre canónico si
# caller aporta identidad acreditada+ID válido, marcadores TVDB/S independientes
# y técnica del snapshot. Sin identidad conserva nombre tracker, jamás nombre IA.
# Mantiene bloques raros añadidos por scraper y evita duplicados/marcadores viejos.
# La temporada sale como `Snn` suelto justo tras el nombre y antes de `[tvdb-N]`:
# el parser anime de Sonarr prueba antes el número absoluto de 2-3 cifras, así
# que `Nombre [tvdb-N] [S01]` se leía como episodio 100/365 si el nombre o el
# fansub llevaba cifras. `Nombre S01 [...]` encaja antes en su regex de pack.
# No consulta SQL/red ni cambia argumentos, archivo torrent o campos persistidos.
# Una parte de temporada (episodes=(inicio, fin)) sale como rango multiepisodio
# `S01E13-E25` (con la E repetida: `S01E13-25` Sonarr lo lee como E13 + absoluto 25)
# o `S00E04` si es un solo episodio; nunca como pack `S01`, que Sonarr tomaría como
# temporada completa.
# Usa: marker_number, technical_blocks, canonical_name, season_marker. La usan: torznab (título
# Torznab), ui/torrents y presentation.
# ------------------------------------------------------------
def compose_publication_title(original_title, enriched_title, tvdb_id=None, season=None, *, canonical=None,
                              episodes=None):
    source = _GENERATED.sub('', enriched_title or '').strip()
    base = _GENERATED.sub('', original_title or source).strip()
    identifier = marker_number(tvdb_id)
    official = canonical_name(canonical) if identifier else None
    if not base and not official:
        return ''
    blocks = list(dict.fromkeys(technical_blocks(source)))
    if original_title and source.startswith(base):
        allowed = set(blocks) | set(re.findall(r'\[[^\]]+\]', source[len(base):]))
        blocks = list(dict.fromkeys(block for block in re.findall(r'\[[^\]]+\]', source) if block in allowed))
    for block in technical_blocks(base):
        base = base.replace(block, '').strip()
        if block not in blocks:
            blocks.append(block)
    label = _LABEL.match(original_title or '') or _LABEL.match(source)
    if official:
        base = official
        if label:
            base = f'{label.group(1)} {base}'
    elif label and label.group(1).casefold() not in base.casefold():
        base = f'{label.group(1)} {base}'
    marker = season_marker(season, episodes)
    if marker:
        base += f' {marker}'
    if identifier:
        base += f' [tvdb-{identifier}]'
    return ' '.join([base, *blocks]).strip()


# ------------------------------------------------------------
# Marcador de temporada publicable: `S01` para temporada completa, `S01E13-E25` para
# una parte (rango con la E repetida) o `S00E04` para un episodio. Un rango inválido
# o incompleto se ignora y queda la temporada sola: nunca se inventa cobertura.
# Devuelve '' si no hay temporada válida. Puro.
# Usa: marker_number. La usan: compose_publication_title y canonical_display_title.
# ------------------------------------------------------------
def season_marker(season, episodes=None):
    number = marker_number(season)
    if number is None:
        return ''
    start, end = (episodes if isinstance(episodes, (tuple, list)) and len(episodes) == 2 else (None, None))
    if type(start) is int and type(end) is int and 0 <= start <= end:
        return f'S{number:02d}E{start:02d}' + (f'-E{end:02d}' if end != start else '')
    return f'S{number:02d}'


# ------------------------------------------------------------
# Decodifica metadata o tags opcionales para su lectura en publicación, con
# json.loads solo si llegan serializados. Devuelve None ante JSON inválido o
# demasiado profundo. Los callers validan la forma y no se modifica la entrada.
# ------------------------------------------------------------
def _decode_publication_json(value):
    if not isinstance(value, (str, bytes, bytearray)):
        return value
    try:
        return json.loads(value)
    except (ValueError, RecursionError):
        return None


# ------------------------------------------------------------
# Lee un objeto de metadata de tracker para título y atributos RSS. Acepta
# dict o JSON, usa _decode_publication_json y devuelve {} si no es un objeto.
# Puro, devuelve la referencia original si ya era un dict.
# ------------------------------------------------------------
def parse_tracker_metadata(value):
    decoded = _decode_publication_json(value)
    return decoded if isinstance(decoded, dict) else {}


# ------------------------------------------------------------
# Convierte los subtítulos en un bloque apto para Release Title en Sonarr.
# Con edición manual solo lee sus etiquetas efectivas, incluso si están vacías.
# Si no, usa el snapshot técnico y recurre a tags/corchetes para fichas antiguas.
# Usa exclusivamente marcadores conocidos, deduplica y mantiene el orden de la
# fuente. Devuelve texto vacío sin idiomas reconocidos. Sin mutaciones ni I/O.
# ------------------------------------------------------------
def _subtitle_block(title, tracker_metadata, tags, has_tags_override):
    fields = []
    if not has_tags_override:
        technical = parse_tracker_metadata(tracker_metadata).get('technical')
        if isinstance(technical, dict) and isinstance(technical.get('subtitles'), str):
            fields = [technical['subtitles']]

    if not fields:
        parsed_tags = _decode_publication_json(tags)
        if isinstance(parsed_tags, list):
            fields = [_SUBTITLE_LABEL.sub('', tag) for tag in parsed_tags
                      if isinstance(tag, str) and _SUBTITLE_LABEL.match(tag)]

    if not fields and not has_tags_override:
        fields = [_SUBTITLE_LABEL.sub('', block) for block in _TITLE_BLOCK.findall(title)
                  if _SUBTITLE_LABEL.match(block)]

    codes = {}
    for field in fields:
        for label in field.split(','):
            normalized = unicodedata.normalize('NFKD', label.casefold())
            normalized = ' '.join(normalized.encode('ascii', 'ignore').decode('ascii').split())
            code = _SUBTITLE_NAMES.get(normalized) or _SUBTITLE_MARKERS.get(normalized)
            if code:
                codes[code] = None
    return '[Subs: ' + ', '.join(codes) + ']' if codes else ''


# ------------------------------------------------------------
# Quita los caracteres prohibidos en XML 1.0. Convierte escalares a texto y
# None a vacío. Comparte esta normalización entre título de la ficha y RSS;
# no escapa CDATA o atributos, ni modifica los valores de origen.
# ------------------------------------------------------------
def filter_xml10_chars(value) -> str:
    return _INVALID_XML_TEXT.sub('', str(value) if value is not None else '')


# ------------------------------------------------------------
# Proyecta el título exacto del RSS a partir del título vigente y las fuentes
# de subtítulos. Traduce el audio explícito, publica dimensiones estándar como
# altura y sustituye subtítulos por el bloque de _subtitle_block para que
# Sonarr los pueda puntuar. Mantiene identidad y técnica restante. Puro, no
# cambia el snapshot y filtra caracteres XML inválidos también para la ficha.
# ------------------------------------------------------------
def sonarr_parser_title(title, *, tracker_metadata=None, tags=None, has_tags_override=False):
    if not title:
        return title

    subtitle_block = _subtitle_block(title, tracker_metadata, tags, has_tags_override)

    # Quita la dimensión de un bloque y conserva altura solo si el par es
    # normalizado. Devuelve texto para la sustitución local, sin I/O.
    def dimension(match):
        return f'{match[2]}p' if (match[1], match[2]) in _VIDEO_HEIGHTS else ''

    # Sustituye el primer bloque de subtítulos y elimina los posteriores.
    # Traduce audio y adapta dimensiones; devuelve el texto del reemplazo.
    # Conserva corchetes ajenos y no modifica el snapshot ni consulta servicios.
    def technical(match):
        nonlocal subtitle_block
        block = match[1]
        if _SUBTITLE_LABEL.match(block):
            replacement, subtitle_block = subtitle_block, ''
            return replacement
        if re.match(r'\s*audio\s*:', block, re.I):
            values = [value.strip() for value in block.partition(':')[2].split(',')]
            return '[Audio: ' + ', '.join(_AUDIO_NAMES.get(value.casefold(), value) for value in values) + ']'
        if _LABEL.fullmatch(match[0]) or not _DIMENSION.search(block):
            return match[0]
        adapted = ' '.join(_DIMENSION.sub(dimension, block).split())
        adapted = re.sub(r',(?:\s*,)+', ',', adapted)
        adapted = re.sub(r'\s+,', ',', adapted).strip(' ,')
        return f'[{adapted}]' if adapted else ''

    adapted = _TITLE_BLOCK.sub(technical, title)
    return ' '.join(filter_xml10_chars(f'{adapted} {subtitle_block}').split())


# ------------------------------------------------------------
# Nombre visible WebUI: canónico acreditado y temporada vigente, sin fansub ni
# bloques técnicos. Mantiene corchetes del nombre oficial; desconocida omite S.
# None si no hay nombre canónico, para conservar fallback tracker/manual legacy.
# Puro, depende de canonical_name/season_marker y no asigna identidad/temporada.
# Una parte de temporada muestra su rango (`S01E13-E25`). La usa: presentation.
# ------------------------------------------------------------
def canonical_display_title(canonical, season, episodes=None):
    name = canonical_name(canonical)
    if not name:
        return None
    marker = season_marker(season, episodes)
    return name + (f' {marker}' if marker else '')
