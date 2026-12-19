"""Prefiltro de listados: reduce ruido antes del raspado, no acredita identidad."""

from difflib import SequenceMatcher
import re
import unicodedata

THRESHOLD = 0.70
_COMMON = frozenset('a an the no ni de del la el los las in of to and wa wo na'.split())


# ------------------------------------------------------------
# Normaliza caja, puntuación/acentos y marcadores explícitos de temporada sin
# eliminar números del nombre (86, 3-gatsu). Conserva orden y repeticiones para
# buscar el nombre contenido. Entradas inválidas/largas devuelven (); sin I/O.
# ------------------------------------------------------------
def tokens(value):
    if not isinstance(value, str) or len(value) > 2000:
        return ()
    value = unicodedata.normalize('NFKD', value.casefold())
    value = ''.join(c for c in value if not unicodedata.combining(c))
    value = re.sub(r'\b(?:s\d{1,3}(?:e\d{1,4})?|(?:temporada|season|temp)\s*\d{1,3})\b', ' ', value)
    return tuple(re.findall(r'[^\W_]+', value, re.UNICODE))


# ------------------------------------------------------------
# Busca la consulta normalizada dentro del título, ignorando separadores, pero
# con inicio/final en límites de palabra: Go-Toubun == Gotoubun, 86 != 186.
# Conserva orden/repeticiones y admite prefijos/sufijos de longitud arbitraria
# dentro del límite de tokens(). Índice de límites construido una sola vez;
# función pura, sin cachés globales ni identificación de series.
# ------------------------------------------------------------
def _contains_name(wanted, available):
    compact = ''.join(wanted)
    joined = ''.join(available)
    start = end = 0
    boundaries = {0}
    for word in available:
        end += len(word)
        boundaries.add(end)
    for word in available:
        if start + len(compact) in boundaries and joined.startswith(compact, start):
            return True
        start += len(word)
    return False


# ------------------------------------------------------------
# Nombre contenido completo devuelve 100%, sin penalizar fansub, temporada o
# texto anterior/posterior. Si no aparece literalmente normalizado, cobertura
# asimétrica tolera erratas >=70% en palabras >=4 letras; exige además 70% del
# peso Y de palabras significativas. Compartir solo «girlfriend» no valida
# «Rent a girlfriend». Consultas <=3/números exigen igualdad; candidato mínimo
# de 3 letras permite una omisión como Rent/Rnt. Cada ocurrencia remota
# se usa una vez. Depende de tokens/_contains_name/SequenceMatcher, no de Sonarr,
# SQL ni red; devuelve (aceptado, score), nunca acredita identidad. RSS pasa;
# entradas inválidas fallan cerradas. El umbral de identidad posterior no cambia.
# Un sufijo interno que omite >=3 letras iniciales no acredita por sí solo una
# palabra compuesta (RentAGirlfriend/Girlfriend), con igual regla en cualquier caja.
# ------------------------------------------------------------
def _single_name_match(query, title):
    if isinstance(query, str) and not query.strip():
        return True, 1.0
    wanted, available = tokens(query), list(tokens(title))
    if not wanted or not available:
        return False, 0.0
    if _contains_name(wanted, available):
        return True, 1.0
    significant = [word for word in wanted if word not in _COMMON] or list(wanted)
    matched, weight, total = 0, 0.0, 0.0
    for word in sorted(significant, key=len, reverse=True):
        importance = min(len(word), 8)
        total += importance
        best, best_score = None, 0.0
        for index, candidate in enumerate(available):
            score = 1.0 if word == candidate else 0.0
            if not score and len(word) >= 4 and len(candidate) >= 3 and not any(c.isdigit() for c in word + candidate):
                if word.endswith(candidate) and len(word) - len(candidate) >= 3:
                    continue
                score = SequenceMatcher(None, word, candidate, autojunk=False).ratio()
                if score < THRESHOLD:
                    score = 0.0
            if score > best_score:
                best, best_score = index, score
        if best is not None:
            available.pop(best)
            matched += 1
            weight += importance * best_score
    score = min(weight / total, matched / len(significant))
    return score >= THRESHOLD, score


# ------------------------------------------------------------
# Aplica el MISMO comparador 70% a consulta y todos los aliases de la misma serie
# Sonarr. Conserva la mejor puntuación, devuelve 100% si algún nombre está contenido
# y omite vacíos/invalidos para no activar RSS accidentalmente. Interactiva no
# aporta aliases. Sin I/O/cachés: usa _single_name_match y no acredita identidad.
# ------------------------------------------------------------
def title_match(query, title, *, aliases=()):
    result = _single_name_match(query, title)
    if result[1] == 1.0 or not tokens(query):
        return result
    if not isinstance(aliases, (tuple, list)):
        return result
    for alias in aliases:
        if not tokens(alias):
            continue
        matched = _single_name_match(alias, title)
        if matched[1] > result[1]:
            result = matched
        if result[1] == 1.0:
            break
    return result
