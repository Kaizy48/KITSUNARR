"""Observaciones del primer post Union Fansub, sin navegación ni asignación."""

import re
from urllib.parse import urljoin, urlsplit, parse_qs
import unicodedata

_RELATIONS = {'precuela', 'secuela', 'otros fansubs', 'historia paralela',
              'capitulo alternativo', 'version alternativa', 'relacionado', 'entorno alternativo'}


# ------------------------------------------------------------
# Resuelve enlaces numéricos HTTPS de un host/path fijos. No conserva querys
# adicionales/credenciales/puertos ni hace red; URL malformada devuelve None.
# Se comparte para hilo destino y los IDs torrent observados en el primer post.
# ------------------------------------------------------------
def reference_id(href, *, base, host, path, parameter):
    if not isinstance(href, str) or len(href) > 2048 or re.search(r'[\x00-\x20\\]', href):
        return None
    try:
        parsed = urlsplit(urljoin(base, href))
        if (parsed.scheme != 'https' or parsed.hostname != host or parsed.path != path
                or parsed.username is not None or parsed.password is not None or parsed.port not in (None, 443)):
            return None
        values = parse_qs(parsed.query).get(parameter, [])
        if len(values) != 1 or not re.fullmatch(r'[1-9][0-9]{0,9}', values[0]):
            return None
        return int(values[0])
    except (ValueError, UnicodeError):
        return None

# «Duración: 24 min», «24 min. por episodio», «24 min/ep», «1 h 35 min», «95 minutos», «2 h».
_DURATION = re.compile(r'(?:(?P<hours>[0-9]{1,2})\s*h(?:oras?|rs?|r)?\b\.?\s*(?:y\s+)?)?'
                       r'(?:(?P<minutes>[0-9]{1,3})\s*(?:m|min|mins|minutos?)\b\.?)?'
                       r'\s*(?:(?:/|por|x|cada)\s*(?:ep|cap|episodio|capitulo|capítulo|ova)\b\.?)?', re.I)


# ------------------------------------------------------------
# Minutos declarados en el campo «Duración» del hilo, o None si el texto no es una única
# duración legible (rangos, listas o notas no se interpretan). Pura. Depende de _DURATION.
# La usa: forum_observation.
# ------------------------------------------------------------
def declared_minutes(text):
    match = _DURATION.fullmatch(' '.join(text.split())[:60]) if isinstance(text, str) else None
    if match is None or match['hours'] is None and match['minutes'] is None:
        return None
    total = int(match['hours'] or 0) * 60 + int(match['minutes'] or 0)
    return total if 1 <= total <= 600 else None


# ------------------------------------------------------------
# Lee SOLO primer post de soup ya validado. Exige que su bloque torrent incluya
# el GUID solicitado antes de capturar portada/relaciones; ayudas/replies quedan
# fuera. Devuelve metadata remota acotada (100 aristas/20 torrents) o None, sin SQL,
# HTTP/estado global ni inferencia TVDB/temporada. Titulares y destinos se sanean.
# Sin GUID solo descubre IDs del primer post para visitas de relaciones; la
# ficha deberá verificarse posteriormente con details antes de persistirla.
# Recoge también «Título original» (nombre en romaji/inglés que el foro da a la
# obra) como `original_title`, saneado y acotado; lo usa la identificación
# (IdentityRunner._identity_from_name) cuando la ficha está titulada en español.
# «Duración» se guarda en minutos como `episode_minutes` si es una sola duración legible;
# la usa season_resolution.resolve_season para reconocer especiales.
# ------------------------------------------------------------
def forum_observation(soup, url, source_guid=None):
    post = soup.select_one('.post_body')
    if post is None or source_guid is not None and not re.fullmatch(r'[1-9][0-9]{0,9}', str(source_guid)):
        return None
    ids = set()
    for link in post.select('a[href]'):
        value = reference_id(link.get('href'), base=url, host='torrent.unionfansub.com',
                             path='/details.php', parameter='id')
        if value is not None:
            ids.add(value)
    if not ids or len(ids) > 20 or source_guid is not None and int(source_guid) not in ids:
        return None
    title = soup.title.get_text(' ', strip=True).split('‹')[0].strip() if soup.title else ''
    title = re.sub(r'[\x00-\x1f\x7f]', '', title)[:500]
    relations, seen = [], set()
    for strong in post.select('strong'):
        name = strong.get_text(' ', strip=True).rstrip(':').strip().casefold()
        name = ''.join(c for c in unicodedata.normalize('NFKD', name) if not unicodedata.combining(c))
        if name not in _RELATIONS:
            continue
        for link in strong.parent.select('a[href]'):
            tid = reference_id(link.get('href'), base=url, host='foro.unionfansub.com',
                               path='/showthread.php', parameter='tid')
            if tid is None or (name, tid) in seen:
                continue
            seen.add((name, tid))
            text = re.sub(r'[\x00-\x1f\x7f]', '', link.get_text(' ', strip=True))[:500]
            relations.append(dict(kind=name, thread_id=tid, title=text,
                url=f'https://foro.unionfansub.com/showthread.php?tid={tid}'))
            if len(relations) > 100:
                return None
    fields = {}
    for selector, field, minimum, maximum in (('span.produccion', 'work_year', 1900, 2100),
            ('span.episodios', 'episode_count', 1, 5000)):
        values = {node.get_text(' ', strip=True) for node in post.select(selector)}
        if len(values) == 1:
            value = next(iter(values))
            if re.fullmatch(r'[0-9]{1,4}', value) and minimum <= int(value) <= maximum:
                fields[field] = int(value)
    for label in post.select('strong'):
        key = label.get_text(' ', strip=True).rstrip(':').strip().casefold()
        if key == 'título original' and 'original_title' not in fields:
            text = re.sub(r'(?i)^\s*t[íi]tulo original\s*:\s*', '', label.parent.get_text(' ', strip=True))
            text = ' '.join(re.sub(r'[\x00-\x1f\x7f]', '', text).split())[:300]
            if any(c.isalnum() for c in text):
                fields['original_title'] = text
            continue
        if key == 'duración':
            minutes = declared_minutes(re.sub(r'(?i)^\s*duraci[oó]n\s*:\s*', '', label.parent.get_text(' ', strip=True)))
            if minutes is not None:
                fields['episode_minutes'] = minutes
            continue
        if key not in ('año', 'episodios'):
            continue
        text = label.parent.get_text(' ', strip=True)
        match = re.fullmatch(r'(?:Año|Episodios)\s*:\s*([0-9]{1,4})', text, re.I)
        if match:
            number = int(match[1])
            if key == 'año' and 1900 <= number <= 2100 or key == 'episodios' and 0 < number <= 5000:
                fields['work_year' if key == 'año' else 'episode_count'] = number
    return dict(version=1, verified=True, url=url, title=title, torrent_ids=sorted(ids), relations=relations, **fields)
