"""Normalización conservadora M5, sin IA, persistencia ni autoridad de identidad."""

from dataclasses import dataclass
import re
import unicodedata

from services.metadata.contracts import NormalizationDecision

_NUMBER = r"[0-9]+"
_SEASON = re.compile(
    rf"(?<!\w)[ST](?P<start>{_NUMBER})(?![0-9])"
    rf"(?:\s*[-–—]\s*S(?P<end>{_NUMBER})(?!\w)|(?=E[0-9])|(?!\w))",
    re.IGNORECASE,
)
_WORDS = re.compile(
    rf"(?<!\w)(?:temporada|season)\s*:?\s*(?P<start>{_NUMBER})(?!\w|-[^\W\d_])"
    rf"(?:\s*[-–—]\s*(?:(?:temporada|season)\s*)?(?P<end>{_NUMBER})(?!\w))?",
    re.IGNORECASE,
)
_LABEL = re.compile(
    rf"\s*(?:temporada|season)\s*:\s*(?P<start>{_NUMBER})"
    rf"(?:\s*[-–—]\s*(?P<end>{_NUMBER}))?\s*", re.IGNORECASE,
)
_ORDINAL_EN = re.compile(r'(?<!\w)(?P<start>[0-9]+)(?:st|nd|rd|th)\s+season(?!\w)', re.I)
_ORDINALS = {'primera': 1, 'primer': 1, 'segunda': 2, 'tercera': 3, 'tercer': 3,
             'cuarta': 4, 'quinta': 5, 'sexta': 6, 'septima': 7, 'octava': 8,
             'novena': 9, 'decima': 10}
_ORDINAL_ES = re.compile(r'(?<!\w)(' + '|'.join(_ORDINALS) + r')\s+temporada(?!\w)', re.I)


@dataclass(frozen=True)
class SeasonEvidence:
    # Un rango es evidencia, no permiso para publicar su primera temporada.
    start: int = -1
    end: int = -1
    conflict: bool = False


@dataclass(frozen=True)
class NormalizedRelease:
    decision: NormalizationDecision
    season: SeasonEvidence
    needs_review: bool


# ------------------------------------------------------------
# Limpia espacios y marcadores TVDB sin borrar fansub, técnica ni números de
# secuela. Recibe texto de hasta 500 caracteres; devuelve texto o None si vacío.
# Rechaza controles salvo whitespace común y surrogates con error fijo. No
# interpreta HTML, acredita IDs, accede a red ni altera el texto original.
# ------------------------------------------------------------
def clean_release_text(title):
    if (not isinstance(title, str) or len(title) > 500 or any(
            unicodedata.category(char) in ("Cc", "Cs") and char not in "\t\r\n"
            for char in title)):
        raise ValueError("Texto de normalización inválido.")
    title = re.sub(r"(?i)\[\s*tvdb\s*[-:=]?\s*[^\]]*\]", "", title)
    title = re.sub(r"(?i)\btvdb\s*[-:=]\s*\d+\b", "", title)
    return " ".join(title.split()) or None


# ------------------------------------------------------------
# Reúne marcadores/ordinales del título y etiquetas completas o introducciones
# declarativas de descripción. No interpreta menciones narrativas como «tras la
# temporada…» ni el5de «Segunda temporada5-toubun…». No infiere OVA/resolución.
# Recibe textos validados por normalize_release. Máximo 64 evidencias, sin
# expandir rangos Int32; conflicto/inversión/desbordamiento no elige un valor.
# Devuelve evidencia, no una equivalencia de numeración acreditada por Sonarr.
# ------------------------------------------------------------
def _season_evidence(title, description):
    pairs = set()
    count = 0
    matches = [*_SEASON.finditer(title), *_WORDS.finditer(title), *_ORDINAL_EN.finditer(title)]
    folded_title = ''.join(c for c in unicodedata.normalize('NFKD', title.casefold()) if not unicodedata.combining(c))
    folded_desc = ''.join(c for c in unicodedata.normalize('NFKD', description.casefold()) if not unicodedata.combining(c))
    pairs.update(( _ORDINALS[m.group(1)], _ORDINALS[m.group(1)]) for m in _ORDINAL_ES.finditer(folded_title))
    intro = re.match(r'^\s*(?:(?:continuacion|segunda parte)\s+de\s+(?:la\s+)?)?('
                     + '|'.join(_ORDINALS) + r')\s+temporada\b', folded_desc)
    if intro:
        number = _ORDINALS[intro.group(1)]
        pairs.add((number, number))
    for line in description.splitlines():
        match = _LABEL.fullmatch(line)
        if match is not None:
            matches.append(match)
        if len(matches) > 64:
            return SeasonEvidence(conflict=True)
    for match in matches:
        count += 1
        raw_start = match.group("start")
        raw_end = match.groupdict().get("end") or raw_start
        if len(raw_start) > 10 or len(raw_end) > 10:
            return SeasonEvidence(conflict=True)
        start = int(raw_start)
        end = int(raw_end)
        if count > 64 or not 0 <= start <= end <= 2**31 - 1:
            return SeasonEvidence(conflict=True)
        pairs.add((start, end))
    if len(pairs) > 1:
        return SeasonEvidence(conflict=True)
    return SeasonEvidence(*next(iter(pairs))) if pairs else SeasonEvidence()


# ------------------------------------------------------------
# Genera decisión automática independiente de identificación/IA. Valida título
# (500) y descripción (50.000) sin truncar; solo usa temporada única explícita.
# Rango o contradicción queda -1/revisión, vacío queda None/revisión; sin pista
# conserva -1 sin inventar S01/S00. No modifica lote, snapshot ni consulta Sonarr.
# El caller debe contrastar numeración antes de publicar y aplicar ownership SQL.
# ------------------------------------------------------------
def normalize_release(title, description=""):
    cleaned = clean_release_text(title)
    if (not isinstance(description, str) or len(description) > 50_000 or any(
            unicodedata.category(char) in ("Cc", "Cs") and char not in "\t\r\n"
            for char in description)):
        raise ValueError("Descripción de normalización inválida.")
    season = _season_evidence(cleaned or "", description)
    review = cleaned is None or season.conflict or season.start != season.end
    number = season.start if not review else -1
    return NormalizedRelease(NormalizationDecision(
        normalized_title=cleaned, parsed_season=number, source="automatic"), season, review)


# ------------------------------------------------------------
# Presentación neutral: nombre Sonarr si hay identidad acreditada, si no título
# tracker. IA solo aporta limpieza sin tokens de temporada/episodio inventados;
# nunca sustituye nombre canónico. Numeración explícita se añade desde evidencia,
# no desde modelo. Devuelve texto <=500 sin tocar snapshot ni metainfo.
# ------------------------------------------------------------
def release_title(title, *, canonical=None, translated=None, season=-1):
    source = clean_release_text(title) or ""
    base = clean_release_text(canonical) if canonical else source
    if not canonical and translated:
        proposed = clean_release_text(translated)
        if proposed and not re.search(r"(?i)(?:\bS[0-9]+|\bE[0-9]+|\b(?:season|temporada|episode|episodio)\b)", proposed):
            base = proposed
    if canonical and season >= 0:
        # Solo se conserva episodio unido al marcador de la temporada acreditada.
        episode = re.search(rf"(?i)(?<!\w)S0*{season}E([0-9]{{1,5}}(?:-E?[0-9]{{1,5}})?)(?!\w)", source)
        base += f" S{season:02d}" + ("E" + episode.group(1) if episode else "")
    return (base or None) if len(base or "") <= 500 else source or None
