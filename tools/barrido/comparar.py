"""Compara proyecciones del worker (salidas de reproducir.py o SQLite de campaña) GUID a GUID.

Subcomandos:
  diff A B                 cambios de TVDB/temporada entre dos proyecciones (JSON o .db)
  precision P.json P.db    vínculos sin raíz exacta con el nombre/alias de Sonarr (para revisión manual)
  motivos P.json P.log     fichas vinculadas sin temporada agrupadas por motivo del resolvedor
  metricas P.json [--db D] fichas, con TVDB y con temporada; con --db separa las fichas de solo audio
                           (descriptivas, no publicables en Torznab), las excluye del denominador y
                           divide la temporada en completa, parte de temporada y S00 con/sin episodio

`precision` consulta la biblioteca de Sonarr solo con GET (--sonarr-url, --sonarr-key o
KITSUNARR_BARRIDO_SONARR_KEY). Nada escribe en Sonarr ni en el tracker.
"""
import argparse
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))


# ------------------------------------------------------------
# Carga una proyección GUID → {tvdb, temporada, titulo, ...}: JSON de reproducir.py o SQLite (vía
# informe.proyecciones, en solo lectura).
# La usa: main.
# ------------------------------------------------------------
def cargar(path):
    path = Path(path)
    if path.suffix == '.json':
        return json.loads(path.read_text(encoding='utf-8'))
    from informe import proyecciones
    return proyecciones(path)


# ------------------------------------------------------------
# Métricas del objetivo: fichas, con TVDB, con temporada (≥0) y porcentajes. Con `audio` (conjunto
# de GUID de solo audio) esas fichas salen del cálculo y se cuentan aparte; con `parts` (GUID con
# rango cubierto) la temporada se divide en completa, parte de temporada y especial S00 con o sin
# episodio (sin episodio no se publica). Pura. La usa: main.
# ------------------------------------------------------------
def metricas(data, audio=frozenset(), parts=None):
    rows = {g: r for g, r in data.items() if g not in audio}
    linked = {g: r for g, r in rows.items() if r['tvdb']}
    seasons = sum(r['temporada'] >= 0 for r in linked.values())
    result = dict(fichas=len(rows), tvdb=len(linked), temporada=seasons,
                  pct_tvdb=round(100 * len(linked) / len(rows), 2) if rows else None,
                  pct_temporada=round(100 * seasons / len(linked), 2) if linked else None)
    if audio:
        result['solo_audio_excluidas'] = len(set(audio) & set(data))
    if parts is not None:
        partial = sum(1 for g, r in linked.items() if r['temporada'] > 0 and g in parts)
        special = sum(1 for g, r in linked.items() if r['temporada'] == 0 and g in parts)
        loose = sum(1 for g, r in linked.items() if r['temporada'] == 0 and g not in parts)
        result.update(temporada_completa=seasons - partial - special - loose, parte_de_temporada=partial,
                      especial_con_episodio=special, especial_sin_episodio=loose)
    return result


# ------------------------------------------------------------
# GUID con rango cubierto (parte de temporada o episodio concreto) en la SQLite de salida, en solo
# lectura. Una captura sin la columna (anterior a 0.7.0) devuelve conjunto vacío. La usa: main.
# ------------------------------------------------------------
def partes(db_path):
    db = sqlite3.connect(Path(db_path).resolve().as_uri() + '?mode=ro', uri=True)
    try:
        return {guid for (guid,) in db.execute('select guid from torrentcache where covered_episode_start is not null')}
    except sqlite3.OperationalError:
        return set()


# ------------------------------------------------------------
# GUID cuyas listas de archivos observadas son solo audio/auxiliares (audio_only_snapshot, el mismo
# criterio que Torznab usa para no publicarlas). Lee la SQLite en solo lectura.
# La usa: main.
# ------------------------------------------------------------
def solo_audio(db_path):
    from services.metadata.season_resolution import audio_only_snapshot
    db = sqlite3.connect(Path(db_path).resolve().as_uri() + '?mode=ro', uri=True)
    return {guid for guid, raw in db.execute('select guid, file_entries_json from torrentcache')
            if audio_only_snapshot(raw)}


# ------------------------------------------------------------
# Lista los GUID comunes cuyo (tvdb, temporada) cambia. Devuelve tuplas (tipo, guid, antes, después, título).
# La usa: main.
# ------------------------------------------------------------
def diff(before, after):
    rows = []
    for guid in sorted(set(before) & set(after)):
        a, b = before[guid], after[guid]
        if (a['tvdb'], a['temporada']) != (b['tvdb'], b['temporada']):
            kind = 'tvdb' if a['tvdb'] != b['tvdb'] else 'temp'
            rows.append((kind, guid, (a['tvdb'], a['temporada']), (b['tvdb'], b['temporada']), (b.get('titulo') or '')[:70]))
    return rows


# ------------------------------------------------------------
# Vínculos cuyo título limpio no es igual ni empieza por un nombre/alias Sonarr del ID vinculado.
# Lee títulos/archivos de la SQLite en solo lectura y la biblioteca con un GET.
# La usa: main.
# ------------------------------------------------------------
def precision(data, db_path, url, key):
    from services.metadata.identity import title_key, identity_title, file_identity_title
    request = urllib.request.Request(url.rstrip('/') + '/api/v3/series', headers={'X-Api-Key': key})
    library = json.load(urllib.request.urlopen(request, timeout=60))
    names = {s['tvdbId']: {title_key(s['title'])} | {title_key(a['title']) for a in s.get('alternateTitles', [])}
             for s in library}
    titles = {s['tvdbId']: s['title'] for s in library}
    db = sqlite3.connect(Path(db_path).resolve().as_uri() + '?mode=ro', uri=True)
    doubtful = []
    for guid, row in sorted(data.items()):
        if not row['tvdb']:
            continue
        found = db.execute('select original_title, file_entries_json, fansub_name from torrentcache where guid=?',
                           (guid,)).fetchone()
        if not found:
            continue
        key_title = title_key(identity_title(found[0] or '', found[2]))
        if any(key_title == n or key_title.startswith(n + ' ') for n in names.get(row['tvdb'], ())):
            continue
        files = file_identity_title(json.loads(found[1])) if found[1] else None
        doubtful.append((guid, (found[0] or '')[:80], row['tvdb'], titles.get(row['tvdb']), row['temporada'], files))
    return doubtful


# ------------------------------------------------------------
# Agrupa las fichas vinculadas sin temporada por el último motivo «Resolución de temporada» del log.
# La usa: main.
# ------------------------------------------------------------
def motivos(data, log_path):
    last = {}
    pattern = re.compile(r'Resolución de temporada \| guid=(\S+) \| tvdb=(\d+) \| temporada=(-?\d+) \| motivo=(\S+) \| videos=(\d+)')
    with open(log_path, encoding='utf-8', errors='replace') as stream:
        for line in stream:
            match = pattern.search(line)
            if match:
                last[match[1]] = match.groups()
    groups = defaultdict(list)
    for guid, row in data.items():
        if row['tvdb'] and row['temporada'] < 0:
            reason = last.get(guid, (None, None, None, 'sin_resolucion_registrada', '?'))
            groups[reason[3]].append((guid, (row.get('titulo') or '')[:70], reason[4]))
    return groups


# ------------------------------------------------------------
# CLI de los cuatro subcomandos; imprime texto plano para pegar en informes.
# Usa: cargar, diff, metricas, motivos, partes, precision, solo_audio.
# ------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='cmd', required=True)
    d = sub.add_parser('diff'); d.add_argument('antes'); d.add_argument('despues')
    p = sub.add_parser('precision'); p.add_argument('proyeccion'); p.add_argument('db')
    p.add_argument('--sonarr-url', default='http://localhost:8989')
    p.add_argument('--sonarr-key', default=os.environ.get('KITSUNARR_BARRIDO_SONARR_KEY'))
    m = sub.add_parser('motivos'); m.add_argument('proyeccion'); m.add_argument('log')
    t = sub.add_parser('metricas'); t.add_argument('proyeccion'); t.add_argument('--db')
    args = parser.parse_args()
    if args.cmd == 'diff':
        rows = diff(cargar(args.antes), cargar(args.despues))
        for row in rows:
            print(*row, sep=' | ')
        print(Counter(row[0] for row in rows))
    elif args.cmd == 'precision':
        if not args.sonarr_key:
            parser.error('Falta la clave de Sonarr.')
        data = cargar(args.proyeccion)
        rows = precision(data, args.db, args.sonarr_url, args.sonarr_key)
        print(f"vinculadas {sum(1 for r in data.values() if r['tvdb'])} · sin raíz exacta {len(rows)}")
        for row in rows:
            print(*row, sep=' | ')
    elif args.cmd == 'motivos':
        groups = motivos(cargar(args.proyeccion), args.log)
        counts = Counter({k: len(v) for k, v in groups.items()})
        print(counts)
        for reason, total in counts.most_common():
            print(f'== {reason} ({total})')
            for row in groups[reason]:
                print('  ', *row, sep=' | ')
    else:
        audio = solo_audio(args.db) if args.db else frozenset()
        parts = partes(args.db) if args.db else None
        print(json.dumps(metricas(cargar(args.proyeccion), audio, parts), ensure_ascii=False))


if __name__ == '__main__':
    main()
