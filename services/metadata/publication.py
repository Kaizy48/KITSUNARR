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
_STANDARD_HEIGHTS = {2160, 1440, 1080, 720, 576, 480}
_STANDARD_WIDTHS = {3840: 2160, 2560: 1440, 1920: 1080, 1280: 720, 1024: 576, 854: 480, 853: 480, 852: 480,
                    848: 480, 720: 480, 640: 480}
_HEIGHT_FLOORS = ((2160, 1800), (1440, 1300), (1080, 900), (720, 650), (576, 560), (480, 0))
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
# Bloque de vídeo «sucio» del tracker: rangos de episodios por resolución
# (`001-167: 656x480 167-265: …`), varias resoluciones pegadas, DAR, `1280*720` o
# `1920x1080p`. Sonarr lee esos números como episodios o absolutos y no identifica la
# release. _VIDEO_CODEC reconoce el códec inicial, _VIDEO_RANGE los rangos, _LOOSE_DIMENSION
# las dimensiones sin exigir separación, _BARE_HEIGHT las alturas sueltas y _VIDEO_SOURCE
# el origen entre paréntesis.
# ------------------------------------------------------------
_VIDEO_CODEC = re.compile(r'^\s*(H\.?26[45]|x26[45]|HEVC|AVC|AV1|DivX|XviD|MPEG-?2|VC-1|WMV)\s*,', re.I)
_VIDEO_RANGE = re.compile(r'\d{1,4}\s*-\s*\d{1,4}')
_LOOSE_DIMENSION = re.compile(r'(\d{3,4})\s*[x×*]\s*(\d{3,4})', re.I)
_BARE_HEIGHT = re.compile(r'(?<![\dx×*])(2160|1440|1080|720|576|480)p?(?![\dx×*])', re.I)
_VIDEO_SOURCE = re.compile(r'\((Blu-?ray4K|Blu-?ray|BD|WEB-?DL|Web|HDTV|DVDRip|DVD|DVB|TV|VHS|Laserdisc)\)', re.I)


# ------------------------------------------------------------
# Orígenes del foro (campo «Fuente» de la plantilla: Blu-ray, Blu-ray4K, HD-DVD, DVD,
# Laserdisc, HDTV, DVB, TV, VHS, Web, Desconocida) que Sonarr lee mal: «Web» lo toma
# por HDTV y «Blu-ray4K» por HDTV-2160p. El foro no distingue WEB-DL de WEBRip, así
# que «Web» se publica como WEB-DL. El resto ya se lee bien.
# ------------------------------------------------------------
_SONARR_SOURCES = ((re.compile(r'\(\s*web\s*\)', re.I), '(WEB-DL)'),
                   (re.compile(r'\(\s*blu-?ray\s*4k\s*\)', re.I), '(Blu-ray 4K)'))


# ------------------------------------------------------------
# Traduce los orígenes de un bloque de vídeo a la forma que reconoce Sonarr
# (_SONARR_SOURCES). Solo actúa si el bloque empieza por un códec; otros corchetes
# no cambian. Puro. Usa: _VIDEO_CODEC, _SONARR_SOURCES. La usa: sonarr_parser_title.
# ------------------------------------------------------------
def _sonarr_source(block):
    if not _VIDEO_CODEC.match(block):
        return block
    for pattern, label in _SONARR_SOURCES:
        block = pattern.sub(label, block)
    return block


# ------------------------------------------------------------
# Etiqueta de calidad `NNNp` para una dimensión del bloque de vídeo. Con una
# proporción de imagen plausible (1,2–2,6) usa la mayor de la altura y la altura
# equivalente a 16:9 de la anchura (cinemascope, 4:3, anamórfico). Con una proporción
# imposible (errata del tracker: una cifra de menos o de más) usa la medida que sea
# estándar, primero la altura y luego la anchura; si ninguna lo es, devuelve ''.
# Puro. Usa: _STANDARD_HEIGHTS, _STANDARD_WIDTHS, _HEIGHT_FLOORS.
# La usan: _collapse_video_block y sonarr_parser_title.
# ------------------------------------------------------------
def _height_label(width, height):
    width, height = int(width), int(height)
    if height and 1.2 <= width / height <= 2.6:
        top = max(height, round(width * 9 / 16))
    elif height in _STANDARD_HEIGHTS:
        top = height
    elif width in _STANDARD_WIDTHS:
        top = _STANDARD_WIDTHS[width]
    else:
        return ''
    return next(f'{name}p' for name, floor in _HEIGHT_FLOORS if top >= floor)


# ------------------------------------------------------------
# Reduce un bloque de vídeo sucio a `CÓDEC, NNNp (Origen)`: la mayor resolución vista
# (por altura o, en formatos panorámicos, por anchura) y el último origen declarado,
# sin rangos ni dimensiones extra. Devuelve None si el bloque está limpio (una sola
# dimensión estándar o ninguna, sin rangos) o no empieza por un códec, para que el
# caller aplique la adaptación normal. Puro.
# Usa: _VIDEO_CODEC, _VIDEO_RANGE, _LOOSE_DIMENSION, _BARE_HEIGHT, _VIDEO_SOURCE, _HEIGHT_FLOORS.
# La usa: sonarr_parser_title.
# ------------------------------------------------------------
def _collapse_video_block(block):
    codec = _VIDEO_CODEC.match(block)
    if not codec:
        return None
    dimensions = _LOOSE_DIMENSION.findall(block)
    messy = (_VIDEO_RANGE.search(block) or len(dimensions) > 1
             or re.search(r'\d\s*\*\s*\d|[x×]\s*\d{3,4}p', block, re.I))
    if not messy:
        return None
    heights = []
    for width, height in dimensions:
        if len(height) == 4 and int(height) > 2160:
            height = height[:3]
        heights.append(max(int(height), round(int(width) * 9 / 16)))
    heights += [int(value) for value in _BARE_HEIGHT.findall(_LOOSE_DIMENSION.sub(' ', block))]
    label = ''
    if heights:
        top = max(heights)
        label = next(f'{name}p' for name, floor in _HEIGHT_FLOORS if top >= floor)
    sources = _VIDEO_SOURCE.findall(block)
    parts = [codec.group(1), ' '.join(filter(None, [label, f'({sources[-1]})' if sources else '']))]
    return ', '.join(part for part in parts if part)


# ------------------------------------------------------------
# Proyecta el título exacto del RSS a partir del título vigente y las fuentes
# de subtítulos. Traduce el audio explícito, publica cada dimensión como su calidad
# `NNNp` (_height_label, también con erratas del tracker como `192x1080`), traduce el
# origen a la forma de Sonarr (_sonarr_source: «Web» → WEB-DL), reduce los bloques de vídeo sucios (rangos por resolución) con
# _collapse_video_block y sustituye subtítulos por el bloque de _subtitle_block para que
# Sonarr los pueda puntuar. Mantiene identidad y técnica restante. Puro, no
# cambia el snapshot y filtra caracteres XML inválidos también para la ficha.
# ------------------------------------------------------------
def sonarr_parser_title(title, *, tracker_metadata=None, tags=None, has_tags_override=False):
    if not title:
        return title

    subtitle_block = _subtitle_block(title, tracker_metadata, tags, has_tags_override)

    # Sustituye la dimensión de un bloque por su calidad NNNp (_height_label), o la
    # quita si no se puede deducir. Devuelve texto para la sustitución local, sin I/O.
    def dimension(match):
        return _height_label(match[1], match[2])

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
        collapsed = None if _LABEL.fullmatch(match[0]) else _collapse_video_block(block)
        if collapsed:
            return f'[{_sonarr_source(collapsed)}]'
        if _LABEL.fullmatch(match[0]):
            return match[0]
        if not _DIMENSION.search(block):
            return f'[{_sonarr_source(block)}]'
        adapted = _sonarr_source(' '.join(_DIMENSION.sub(dimension, block).split()))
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
