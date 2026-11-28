"""Evidencia textual de especiales limitada a episodios S00 del mismo Sonarr."""

from difflib import SequenceMatcher
import re

from services.metadata.identity import identity_title, title_key


# ------------------------------------------------------------
# Extrae subtítulo solo tras un prefijo exacto de nombre/alias del padre. No
# consulta ni asigna identidad. Un sufijo numérico aislado (SteinsGate0) no es
# especial y devuelve None. Nombres limitados por contratos del catálogo.
# ------------------------------------------------------------
def special_subtitle(title, names):
    key = title_key(identity_title(title))
    prefixes = sorted({title_key(identity_title(name)) for name in names}, key=len, reverse=True)
    for prefix in prefixes:
        if len(prefix.replace(' ', '')) < 4 or not key.startswith(prefix + ' '):
            continue
        rest = key[len(prefix):].strip()
        if (rest and not re.fullmatch(r'[0-9 ]+', rest)
                and (len(rest.split()) >= 3 or set(rest.split()) & {'movie', 'film', 'pelicula', 'ova', 'oad', 'special', 'especial'})):
            return rest
    return None


# ------------------------------------------------------------
# Contrasta subtítulo dentro de UN padre contra sus episodios S00, sin mezclar
# franquicias. Conserva cifras y exige exactitud o fragmento distintivo≥3palabras
# que cubra≥80%del título del episodio. Tolera Bond/Bonds y artículos. Un Movie
# genérico solo coincide exactamente dentro del padre. Devuelve números S00;
# coincidencias múltiples se conservan como evidencia, nunca eligen un episodio.
# ------------------------------------------------------------
def matching_specials(title, names, episodes):
    subtitle = special_subtitle(title, names)
    if subtitle is None:
        return ()
    # ------------------------------------------------------------
    # Recibe texto de episodio y devuelve tokens normalizados por title_key, sin
    # artículos ingleses y con plurales simples reducidos. Es una proyección pura
    # usada por matching_specials; conserva los números.
    # ------------------------------------------------------------
    def words(value):
        return [word[:-1] if len(word) > 4 and word.endswith('s') else word
                for word in title_key(value).split() if word not in ('the', 'a', 'an')]
    source = words(subtitle)
    matches = []
    for episode in episodes:
        if episode.get('season_number') != 0 or not episode.get('title'):
            continue
        name = episode['title']
        tail = special_subtitle(name, names)
        target = words(tail if tail is not None else name)
        if not target:
            continue
        exact = source == target
        block = SequenceMatcher(None, source, target, autojunk=False).find_longest_match()
        distinctive = block.size >= 3 and block.size / len(target) >= .8
        if (exact or distinctive) and re.findall(r'\d+', ' '.join(target)) == re.findall(r'\d+', ' '.join(source)):
            matches.append(episode['episode_number'])
    return tuple(matches)
